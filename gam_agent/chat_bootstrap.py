"""Wait for secure runtime setup before connecting the campaign worker."""
import json,os,signal,tempfile,threading
from pathlib import Path

def main():
    stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    if os.getenv('CAMPAIGN_SETUP_CHECK','false').lower()=='true':
        from .chat_probe import probe
        probe()
        print('Read-only checks finished. Campaign processing remains disabled.',flush=True)
        while not stop.is_set():stop.wait(30)
        return
    last=None
    while not stop.is_set():
        missing=[]
        if os.environ.get('CAMPAIGN_WORKER_ENABLED','false').lower()!='true':missing.append('CAMPAIGN_WORKER_ENABLED=true')
        for name in ('OPENAI_API_KEY','OPENAI_MODEL','CAMPAIGN_SITE_URL','CAMPAIGN_SITE_SERVICE_TOKEN','CAMPAIGN_CONFIG_JSON'):
            if not os.getenv(name):missing.append(name)
        if not (os.getenv('GAM_SERVICE_ACCOUNT_JSON') or Path(os.getenv('GOOGLE_APPLICATION_CREDENTIALS','/etc/secrets/service-account.json')).is_file()):missing.append('GAM credential (secret file or GAM_SERVICE_ACCOUNT_JSON)')
        if not missing:break
        message='Setup pending: '+', '.join(missing)
        if message!=last:print(message,flush=True);last=message
        stop.wait(30)
    if stop.is_set():return
    if os.getenv('GAM_SERVICE_ACCOUNT_JSON'):
        value=json.loads(os.environ['GAM_SERVICE_ACCOUNT_JSON'])
        if value.get('type')!='service_account' or not value.get('private_key'):raise ValueError('Invalid service-account credential structure')
        fd,path=tempfile.mkstemp(prefix='gam-credential-',suffix='.json');os.fchmod(fd,0o600)
        with os.fdopen(fd,'w') as out:json.dump(value,out)
        os.environ['GOOGLE_APPLICATION_CREDENTIALS']=path
    else:path=None
    try:
        from .chat_worker import main as worker_main
        worker_main()
    finally:
        if path:Path(path).unlink(missing_ok=True)

if __name__=='__main__':main()
