"""Generate a compact GAM preview-link set without opening a browser."""
from datetime import datetime,timezone
from pathlib import Path
from .preview_capture import Selections,page_host
from .plan import normalize_url


def preview_candidates(plan,result,config):
    candidates=[]
    for index,booked in enumerate(result['line_items']):
        line=plan['line_items'][index]
        assets={c['asset_id']:c['asset'] for c in line['creatives']}
        sites=list(booked.get('sites') or line['sites'])
        if 'run_of_network' in sites:sites=list(config['preview_url_pools'])
        for creative in booked['creatives']:
            asset=assets[creative['asset_id']]
            candidates.append({'line_item_id':int(booked['id']),'creative_id':int(creative['id']),
                'creative_name':creative['name'],'sites':list(dict.fromkeys(sites)),
                'size':{'width':asset['width'],'height':asset['height']}})
    return candidates


def minimum_preview_pairs(candidates):
    """Minimum edge cover of creatives and their eligible publications."""
    matched={}
    def assign(index,seen):
        for site in candidates[index]['sites']:
            if site in seen:continue
            seen.add(site)
            if site not in matched or assign(matched[site],seen):
                matched[site]=index;return True
        return False
    for index in range(len(candidates)):assign(index,set())
    pairs=[(index,site) for site,index in matched.items()]
    covered={index for index,_ in pairs}
    for index,candidate in enumerate(candidates):
        if index not in covered and candidate['sites']:
            site=min(candidate['sites'],key=lambda s:sum(pub==s for _,pub in pairs))
            pairs.append((index,site))
    for site in dict.fromkeys(s for c in candidates for s in c['sites']):
        if any(pub==site for _,pub in pairs):continue
        index=min((i for i,c in enumerate(candidates) if site in c['sites']),key=lambda i:sum(c==i for c,_ in pairs))
        pairs.append((index,site))
    return sorted(pairs)


def generate_preview_links(plan,result,config,workdir,gam):
    candidates=preview_candidates(plan,result,config)
    expected_sites=set(s for c in candidates for s in c['sites'])
    expected_sizes={str(c['size']['width'])+'x'+str(c['size']['height']) for c in candidates}
    links=[];failures=[]
    choices=Selections(Path(workdir)/'preview-link-choices.sqlite3')
    try:
        for index,site in minimum_preview_pairs(candidates):
            candidate=candidates[index];record={k:v for k,v in candidate.items() if k!='sites'}
            record['publication']=site
            try:
                pool=config['preview_url_pools'].get(site) or []
                page=choices.candidates(record['line_item_id'],record['creative_id'],site,pool)[0]
                url=str(gam.service('LineItemCreativeAssociationService').getPreviewUrl(record['line_item_id'],record['creative_id'],page))
                url=normalize_url(url)
                if page_host(url)!=page_host(page):raise ValueError('Unexpected preview host')
                choices.select(record['line_item_id'],record['creative_id'],site,page)
                links.append({**record,'url':url,'page_url':page,'appearance_verified':False,
                    'generated_at':datetime.now(timezone.utc).isoformat()})
            except Exception as error:
                failures.append({**record,'reason':'GAM preview URL could not be generated','error_type':type(error).__name__})
    finally:choices.close()
    covered_creatives={(p['line_item_id'],p['creative_id']) for p in links}
    expected_creatives={(p['line_item_id'],p['creative_id']) for p in candidates}
    covered_sites={p['publication'] for p in links}
    covered_sizes={str(p['size']['width'])+'x'+str(p['size']['height']) for p in links}
    complete=bool(candidates) and covered_creatives==expected_creatives and covered_sites==expected_sites and covered_sizes==expected_sizes
    return {'preview_links':links,'preview_failures':failures,'preview_coverage':{
        'complete':complete,'creatives_expected':len(expected_creatives),'creatives_covered':len(covered_creatives),
        'sizes_expected':sorted(expected_sizes),'sizes_covered':sorted(covered_sizes),
        'publications_expected':sorted(expected_sites),'publications_covered':sorted(covered_sites)}}
