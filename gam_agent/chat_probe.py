"""Read-only hosted checks. Never books, claims jobs, or sends messages."""
import json,os,ssl,subprocess,urllib.request,signal
from contextlib import contextmanager
from pathlib import Path
from .chat_worker import Site,SiteError,connection_check

@contextmanager
def deadline(seconds):
    old=signal.getsignal(signal.SIGALRM)
    def expired(*_):raise TimeoutError('Connection check timed out')
    signal.signal(signal.SIGALRM,expired);signal.alarm(seconds)
    try:yield
    finally:signal.alarm(0);signal.signal(signal.SIGALRM,old)

def probe():
    config=json.loads(os.environ.get('CAMPAIGN_CONFIG_JSON') or Path('campaign-chat-config.json').read_text())
    root=Path(os.getenv('AGENT_WORKDIR','agent-data'));checks={}
    try:
        print('CAMPAIGN_CHECK starting GAM read-only check',flush=True)
        with deadline(45):connection_check(config,root)
        catalog=json.loads((root/'chat-inventory-catalog.json').read_text())
        print('CAMPAIGN_GAM_CATALOG '+json.dumps(catalog),flush=True)
        checks['gam']='verified_read_only'
    except Exception as error:checks['gam']=type(error).__name__
    try:
        print('CAMPAIGN_CHECK starting OpenAI model-access check',flush=True)
        import certifi
        from urllib.parse import quote
        req=urllib.request.Request('https://api.openai.com/v1/models/'+quote(os.environ['OPENAI_MODEL'],safe=''),headers={'Authorization':'Bearer '+os.environ['OPENAI_API_KEY']})
        with urllib.request.urlopen(req,timeout=30,context=ssl.create_default_context(cafile=certifi.where())) as response:checks['openai']='verified' if response.status==200 else 'unexpected_status'
    except Exception as error:checks['openai']=type(error).__name__
    try:
        print('CAMPAIGN_CHECK starting private chat check',flush=True)
        site=Site(os.environ['CAMPAIGN_SITE_URL'],os.environ['CAMPAIGN_SITE_SERVICE_TOKEN'])
        try:site.json('GET','/jobs/00000000-0000-0000-0000-000000000000')
        except SiteError as error:
            if error.status!=404:raise
        checks['private_chat']='verified'
    except Exception as error:checks['private_chat']=type(error).__name__
    try:
        result=subprocess.run(['google-chrome','--version'],capture_output=True,timeout=15)
        checks['chrome']='installed' if result.returncode==0 else 'unavailable'
    except Exception as error:checks['chrome']=type(error).__name__
    print('CAMPAIGN_CONNECTION_CHECK '+json.dumps(checks),flush=True)
    return checks
