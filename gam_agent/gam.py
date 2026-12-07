"""SOAP write adapter. The existing REST reporting sync remains unchanged."""
from datetime import datetime
from pathlib import Path
from hashlib import sha256
import copy,os

def soap_datetime(value, timezone):
    from zoneinfo import ZoneInfo
    d=datetime.fromisoformat(value).astimezone(ZoneInfo(timezone))
    return {'date':{'year':d.year,'month':d.month,'day':d.day},'hour':d.hour,
            'minute':d.minute,'second':d.second,'timeZoneId':timezone}

class GAM:
    def __init__(self,config):
        from googleads import ad_manager,oauth2
        from zeep.helpers import serialize_object
        self.serialize=serialize_object;self.config=config
        credentials=os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')
        if not credentials: raise ValueError('Set GOOGLE_APPLICATION_CREDENTIALS to the GAM service-account JSON path')
        oauth=oauth2.GoogleServiceAccountClient(credentials,oauth2.GetAPIScope('ad_manager'))
        self.client=ad_manager.AdManagerClient(oauth,'Cityside-email-agent',network_code=config['network_code'])
    def service(self,name): return self.client.GetService(name,version=self.config['api_version'])
    def find(self,service,method,query):
        page=getattr(self.service(service),method)({'query':query+' LIMIT 2'})
        return [self.serialize(x) for x in (page['results'] or [])] if page and page['results'] else []
    def one(self,service,method,query):
        rows=self.find(service,method,query)
        if len(rows)!=1: raise ValueError('Expected exactly one GAM object: '+query)
        return rows[0]
    def inspect(self):
        rule=self.config['red_oak']
        return {'order':self.one('OrderService','getOrdersByStatement',f"WHERE id = {rule['order_id']}"),
                'reference':self.one('LineItemService','getLineItemsByStatement',f"WHERE id = {rule['reference_line_item_id']}")}
    def create_line_item(self,payload):
        return self.serialize(self.service('LineItemService').createLineItems([payload])[0])
    def create_creative(self,payload):
        return self.serialize(self.service('CreativeService').createCreatives([payload])[0])
    def associate(self,line_item_id,creative_id):
        self.service('LineItemCreativeAssociationService').createLineItemCreativeAssociations([
            {'lineItemId':line_item_id,'creativeId':creative_id}])

def payload_from_reference(plan,reference,config):
    rule=config['red_oak']
    if int(reference['orderId'])!=rule['order_id']: raise ValueError('Reference belongs to a different order')
    if reference['lineItemType']!='STANDARD' or reference['costType']!='CPM':
        raise ValueError('Reference is no longer Standard/CPM; inspect its settings')
    # Copy only inventory targeting from the live reference; no historical dates,
    # creatives, delivery counters, custom targeting, or client-owned identifiers.
    inventory=copy.deepcopy((reference.get('targeting') or {}).get('inventoryTargeting'))
    if not inventory or inventory.get('targetedPlacementIds') or inventory.get('excludedAdUnits'):
        raise ValueError('Reference no longer has simple run-of-network inventory')
    targeted=inventory.get('targetedAdUnits') or []
    if len(targeted)!=1 or not targeted[0].get('includeDescendants'):
        raise ValueError('Reference inventory is not the expected network root')
    # Verify the ad-unit really is the network root in apply(), not by its display name.
    return {'orderId':rule['order_id'],'name':plan['name'],
      'externalId':'email-agent:'+plan['request_key'],
      'lineItemType':'STANDARD','priority':8,'costType':'CPM',
      'costPerUnit':{'currencyCode':'USD','microAmount':8_000_000},
      'primaryGoal':{'goalType':'LIFETIME','unitType':'IMPRESSIONS','units':14000},
      'creativePlaceholders':[{'size':{'width':300,'height':600,'isAspectRatio':False}}],
      'startDateTime':soap_datetime(plan['start'],config['timezone']),
      'startDateTimeType':plan.get('start_mode','USE_START_DATE_TIME'),'endDateTime':soap_datetime(plan['end'],config['timezone']),
      'unlimitedEndDateTime':False,'creativeRotationType':'EVEN','deliveryRateType':'EVENLY',
      'roadblockingType':'ONE_OR_MORE','environmentType':'BROWSER','childContentEligibility':'DISALLOWED',
      'targeting':{'inventoryTargeting':inventory}}

def apply(plan,config,journal,gam=None):
    rule=config['red_oak']
    if plan['status']!='ready' or plan.get('reasons'): raise ValueError('Plan requires clarification; no GAM writes performed')
    if plan['action']!='new_line_item' or plan['order_id']!=rule['order_id'] or plan['network_code']!=config['network_code']:
        raise ValueError('Plan is outside the configured rule')
    if plan['reference_line_item_id']!=rule['reference_line_item_id']: raise ValueError('Reference ID mismatch')
    if plan['impressions']!=14000 or plan['cpm_usd']!=8 or plan['size']!={'width':300,'height':600}:
        raise ValueError('Plan settings differ from the agreed Spotlight rule')
    from zoneinfo import ZoneInfo
    clock=datetime.now(ZoneInfo(config['timezone']))
    if plan.get('start_mode')=='IMMEDIATELY':
        import re
        if (plan.get('source_request_date')!=clock.date().isoformat()
            or datetime.fromisoformat(plan['start']).date()!=clock.date()
            or not (re.search(r'\b(?:asap|immediately|right now)\b',plan.get('date_expression',''),re.I)
                    or (plan.get('start_today_authorized') and re.search(r'\btoday\b',plan.get('date_expression',''),re.I)))):
            raise ValueError('Immediate start is authorized only on the requested day; clarify scheduling')
    elif datetime.fromisoformat(plan['start'])<=clock:
        raise ValueError('Requested start has passed; rebuild with clarified scheduling')
    data=Path(plan['asset']['path']).read_bytes()
    if sha256(data).hexdigest()!=plan['asset']['sha256']: raise ValueError('Creative file changed after planning')
    gam=gam or GAM(config)
    live=gam.inspect();reference=live['reference'];order=live['order']
    if order.get('isArchived') or reference.get('isArchived'): raise ValueError('Order/reference is archived')
    if order.get('status')!='APPROVED': raise ValueError('Existing order must be APPROVED; agent will not approve orders')
    advertiser=int(order['advertiserId'])
    payload=payload_from_reference(plan,reference,config)
    network=gam.serialize(gam.service('NetworkService').getCurrentNetwork())
    root=str(network['effectiveRootAdUnitId'])
    if str(payload['targeting']['inventoryTargeting']['targetedAdUnits'][0]['adUnitId'])!=root:
        raise ValueError('Reference does not target the effective network root')
    key=plan['request_key'];prior=journal.get(key)
    if prior:
        if prior['status']=='complete': return prior
        raise ValueError('Request already started. Inspect its journal/GAM objects before any retry; do not delete state.')
    # Deterministic GAM marker also protects re-forwarding after a local state loss.
    existing=gam.find('LineItemService','getLineItemsByStatement',f"WHERE externalId = 'email-agent:{key}'")
    if existing: raise ValueError('Matching GAM line item already exists; reconcile it before proceeding')
    if not journal.claim(key): raise ValueError('Another worker claimed this request')
    progress={}
    try:
        line=gam.create_line_item(payload);progress['line_item_id']=int(line['id'])
        journal.save(key,'line_item_created',**progress)
        creative=gam.create_creative({'xsi_type':'ImageCreative','advertiserId':advertiser,
          'name':payload['name'][:240], 'size':{'width':300,'height':600,'isAspectRatio':False},
          'destinationUrl':plan['destination_url'],'destinationUrlType':'CLICK_TO_WEB',
          'primaryImageAsset':{'fileName':Path(plan['asset']['path']).name,'assetByteArray':data}})
        progress['creative_id']=int(creative['id']);journal.save(key,'creative_created',**progress)
        gam.associate(progress['line_item_id'],progress['creative_id'])
        # Do not silently approve orders, reserve inventory, or resume held entities.
        progress['delivery_status']=line.get('status','UNKNOWN')
        progress['note']='Creative associated. Verify reservation, delivery status, and forecast in GAM before launch.'
        journal.save(key,'complete',**progress)
        return {'status':'complete',**progress}
    except Exception as exc:
        journal.save(key,'needs_reconciliation',**progress,error_type=type(exc).__name__)
        raise
