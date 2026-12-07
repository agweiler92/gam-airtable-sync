"""Deterministic Red Oak rule and date checks, independent of AI/API calls."""
from datetime import datetime,date,time,timedelta
from zoneinfo import ZoneInfo
from hashlib import sha256
from urllib.parse import urlsplit
import ipaddress,json,re

WEEKDAYS=['monday','tuesday','wednesday','thursday','friday','saturday','sunday']


def normalize_url(value):
    value=value.strip().rstrip('.,;')
    markdown=re.fullmatch(r'\[[^\]\r\n]*\]\((https?://[^\s]+)\)',value)
    if markdown: value=markdown[1]
    if any(c.isspace() for c in value):
        raise ValueError('Destination URL must not contain whitespace')
    if '://' not in value: value='https://'+value
    u=urlsplit(value)
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password:
        raise ValueError('Destination must be an HTTP(S) URL without embedded credentials')
    if '.' not in u.hostname or u.hostname.endswith(('.local','.localhost','.internal')):
        raise ValueError('Destination must be a public hostname')
    try: ipaddress.ip_address(u.hostname)
    except ValueError: pass
    else: raise ValueError('IP address destinations need manual review')
    host=u.hostname.lower()
    port=u.port
    if port and not (u.scheme=='https' and port==443 or u.scheme=='http' and port==80): host+=':'+str(port)
    from urllib.parse import urlunsplit
    return urlunsplit((u.scheme.lower(),host,u.path or '/',u.query,u.fragment))

def urls_in_evidence(evidence):
    # Find actual URL tokens within a verbatim sentence, excluding email domains.
    pattern=r'''(?<![\w@])(?:https?://|www\.)[^\s<>"\[\]]+|(?<![\w@./])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?::\d+)?(?:[/?#][^\s<>"\[\]]*)?'''
    urls=set()
    for token in re.findall(pattern,evidence):
        token=token.rstrip('.,;')
        while token.endswith(')') and token.count(')')>token.count('('): token=token[:-1]
        try: urls.add(normalize_url(token))
        except ValueError: continue
    return urls

def build_plan(mail, extracted, config, now=None):
    tz=ZoneInfo(config['timezone']);now=now or datetime.now(tz)
    if now.tzinfo is None: raise ValueError('now must have a timezone')
    reasons=[];rule=config['red_oak'];text=mail['subject']+'\n'+mail['forwarding_note']+'\n'+mail['client_message']
    from .intake import intake_reason
    intake_problem=intake_reason(mail,config)
    if intake_problem:reasons.append(intake_problem)
    if mail['forwarder'] not in [s.lower() for s in config['trusted_forwarders']]:
        reasons.append('Forwarder is not in trusted_forwarders')
    sender=mail['original_sender'].rsplit('@',1)[-1]
    internal=mail.get('intake_mode')=='direct' and config.get('allow_internal_requests',True)
    if sender!=rule['sender_domain'] and not internal:
        reasons.append('Original sender does not match the Red Oak rule')
    if not any(re.search(r'\b'+re.escape(word)+r'\b',text,re.I) for word in rule['keywords']):
        reasons.append('No Spotlight keyword found')
    if extracted.get('action')!='new_line_item': reasons.append('Only Red Oak new-line-item creation is implemented in v1')
    reasons.extend(extracted.get('uncertainties') or [])
    # Explicit override keywords cannot be overruled by the classifier.
    if re.search(r'\b(?:replace|add)\s+creative\b|\bnew\s+order\b',mail['forwarding_note'],re.I):
        reasons.append('Forwarding note requests an action outside the v1 rule')
    name=extracted.get('name','').strip()
    if not name or len(name)>180: reasons.append('Missing or excessively long campaign name')
    if not name or name.lower() not in text.lower():
        # Names may combine property and agent; require recognizable property content instead.
        tokens=[t for t in re.findall(r'[\w]+',name.lower()) if len(t)>2]
        if not tokens or any(t not in text.lower() for t in tokens): reasons.append('Campaign name is not grounded in the email')
    try:
        url=normalize_url(extracted.get('destination_url',''))
        evidence=extracted.get('destination_evidence','').strip()
        if not evidence or evidence not in text or urls_in_evidence(evidence)!={url}:
            reasons.append('Destination URL lacks matching verbatim evidence')
    except ValueError as e: url='';reasons.append(str(e))
    source=extracted.get('date_source');expression=extracted.get('date_expression','').strip()
    source_text=mail.get(source,'') if source in ('forwarding_note','client_message','schedule_context') else ''
    start=None;end=None;immediate=False;request_day=None;today_authorized=False
    if not expression or expression not in source_text:
        reasons.append('Missing start-date evidence in the selected source')
    try:
        day=date.fromisoformat(extracted.get('start_date') or '')
        weekday=next((i for i,w in enumerate(WEEKDAYS) if re.search(r'\b'+w+r'\b',expression,re.I)),None)
        explicit_iso=re.search(r'\b\d{4}-\d{2}-\d{2}\b',expression)
        if explicit_iso and date.fromisoformat(explicit_iso[0])!=day: reasons.append('Start date does not match explicit ISO date')
        explicit_now=bool(re.search(r'\b(?:asap|immediately|right now)\b',expression,re.I))
        relative=weekday is not None or bool(re.search(r'\b(today|tomorrow)\b',expression,re.I)) or explicit_now
        if relative:
            reference=mail.get({'forwarding_note':'forwarded_at','client_message':'original_at','schedule_context':'schedule_at'}.get(source,''))
            if not reference: reasons.append('Relative date has no original message timestamp')
            else:
                ref=datetime.fromisoformat(reference).astimezone(tz).date()
                if re.search(r'\bnext\b',expression,re.I): reasons.append('Ambiguous "next" date needs clarification')
                if weekday is not None:
                    expected=ref+timedelta(days=(weekday-ref.weekday())%7)
                    if expected!=day: reasons.append('Weekday interpretation conflicts with the source timestamp')
                elif re.search(r'\btomorrow\b',expression,re.I) and day!=ref+timedelta(days=1): reasons.append('Tomorrow date mismatch')
                elif re.search(r'\btoday\b',expression,re.I) and day!=ref: reasons.append('Today date mismatch')
        if source=='client_message' and re.search(r'\b(start|begin|launch|run|running)\b.{0,50}(?:\d|monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow)',mail['forwarding_note'],re.I):
            reasons.append('Possible date override in forwarding note; clarify before applying')
        if not relative and expression:
            from dateutil import parser as date_parser
            reference=mail.get({'forwarding_note':'forwarded_at','client_message':'original_at','schedule_context':'schedule_at'}.get(source,''))
            if not reference:
                reasons.append('Calendar date needs a source timestamp to validate its year')
            else:
                ref=datetime.fromisoformat(reference).astimezone(tz)
                try:
                    # dayfirst is intentionally false; numeric non-ISO dates are ambiguous.
                    if re.search(r'\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b',expression) and not explicit_iso:
                        reasons.append('Numeric date format needs clarification; use YYYY-MM-DD or month name')
                    expected=date_parser.parse(expression,fuzzy=True,default=datetime(ref.year,1,1)).date()
                    if not re.search(r'\b\d{4}\b',expression) and expected<ref.date():
                        expected=expected.replace(year=expected.year+1)
                    if expected!=day: reasons.append('Calendar date interpretation conflicts with source evidence')
                except (ValueError,OverflowError):
                    reasons.append('Start-date expression could not be independently validated')
        raw_time=extracted.get('start_time')
        start_clock=time.fromisoformat(raw_time) if raw_time else time(0,0)
        if start_clock.tzinfo: reasons.append('Start time must use the configured Pacific timezone')
        start=datetime.combine(day,start_clock,tz)
        # Immediate means now only on the date of the authorizing message, never on a later replay.
        from .batch import latest_content,authorized_today_start
        active=latest_content(source_text)
        explicit_now=bool(re.search(r'\b(?:asap|immediately|right now)\b',expression,re.I))
        reference=mail.get({'forwarding_note':'forwarded_at','client_message':'original_at','schedule_context':'schedule_at'}.get(source,''))
        request_day=datetime.fromisoformat(reference).astimezone(tz).date() if reference else None
        if explicit_now and request_day!=day:
            reasons.append('Immediate-start date conflicts with the source message date')
        inherited_today=(source=='schedule_context' and mail.get('schedule_provenance')
                         and expression.casefold()=='today' and re.search(r'\bstart\b',source_text,re.I))
        today_authorized=bool(authorized_today_start(mail,extracted) or inherited_today)
        immediate=((explicit_now or today_authorized) and not raw_time and expression in active
                   and request_day==day==now.astimezone(tz).date())
        # Never invent an immediate start or silently roll a past date forward.
        if start<now and not immediate: reasons.append('Requested start timestamp has passed; clarify the start time/date')
        end=datetime.combine(day+timedelta(days=rule['duration_days']-1),time(23,59,59),tz)
    except (ValueError,TypeError): reasons.append('Missing or invalid start date/time')
    candidates={a['sha256']:a for a in mail['attachments'] if a['width']==rule['width'] and a['height']==rule['height']}
    if len(candidates)!=1: reasons.append('Expected exactly one distinct 300x600 image attachment')
    asset=next(iter(candidates.values()),None)
    # Semantic identity survives re-forwarding; changed destinations or schedules become distinct requests.
    identity={'rule':'red_oak_spotlight','order_id':rule['order_id'],
       'url':url,'start':('IMMEDIATELY:'+start.date().isoformat()) if immediate else (start.isoformat() if start else None),'image':asset['sha256'] if asset else None}
    key=sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    return {'schema_version':1,'status':'needs_review' if reasons else 'ready','reasons':list(dict.fromkeys(reasons)),
      'request_key':key,'action':'new_line_item','network_code':config['network_code'],
      'order_id':rule['order_id'],'reference_line_item_id':rule['reference_line_item_id'],
      'name':name,'destination_url':url,'start':start.isoformat() if start else None,
      'start_mode':'IMMEDIATELY' if immediate else 'USE_START_DATE_TIME',
      'start_today_authorized':today_authorized,
      'source_request_date':request_day.isoformat() if request_day else None,
      'end':end.isoformat() if end else None,'impressions':rule['impressions'],'cpm_usd':rule['cpm_usd'],
      'size':{'width':rule['width'],'height':rule['height']},'targeting':'run_of_network',
      'date_source':source,'date_expression':expression,'asset':asset,
      'source':{'message_id':mail['message_id'],'raw_sha256':mail['raw_sha256'],'forwarder':mail['forwarder']},
      'extraction':extracted}
