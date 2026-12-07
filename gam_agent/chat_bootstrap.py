"""Wait for secure runtime setup before connecting the campaign worker."""
import json,os,signal,tempfile,threading,subprocess,time
from pathlib import Path

def main():
    print('CAMPAIGN_BOOT Python worker started',flush=True)
    stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    if os.getenv('CAMPAIGN_VALIDATION_RUN','false').lower()=='true' or os.getenv('CAMPAIGN_BROWSERLESS_TEST','false').lower()=='true':
        if os.getenv('CAMPAIGN_WORKER_ENABLED','false').lower()=='true':raise RuntimeError('Validation requires disabled bookings')
        display=subprocess.Popen(['Xvfb',':98','-screen','0','1440x1100x24','-nolisten','tcp','-ac'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        os.environ['DISPLAY']=':98';until=time.monotonic()+10
        while not Path('/tmp/.X11-unix/X98').exists() and display.poll() is None and time.monotonic()<until:time.sleep(.1)
        try:
            from .chat_validation import run_validation,network_diagnostics
            from .browserless_validation import run_browserless_test
            if os.getenv('CAMPAIGN_BROWSERLESS_TEST','false').lower()=='true':run_browserless_test()
            elif os.getenv('CAMPAIGN_NETWORK_DIAGNOSTIC','false').lower()=='true':network_diagnostics()
            else:run_validation()
        except Exception as error:print('CAMPAIGN_VALIDATION_ERROR '+type(error).__name__,flush=True)
        finally:
            display.terminate()
            try:display.wait(timeout=3)
            except subprocess.TimeoutExpired:display.kill();display.wait()
        while not stop.is_set():stop.wait(30)
        return
    if os.getenv('CAMPAIGN_SETUP_CHECK','false').lower()=='true':
        from .chat_probe import probe
        try:probe()
        except Exception as error:print('CAMPAIGN_CONNECTION_CHECK '+json.dumps({'startup':type(error).__name__}),flush=True)
        print('Read-only checks finished. Campaign processing remains disabled.',flush=True)
        while not stop.is_set():stop.wait(30)
        return
    if os.getenv('CAMPAIGN_VALIDATION_LINK_EXPORT','false').lower()=='true':
        from .chat_validation import export_validation_link
        try:export_validation_link()
        except Exception as error:print('CAMPAIGN_REPORT_LINK_ERROR '+type(error).__name__,flush=True)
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
    display=None
    try:
        if os.getenv('CAMPAIGN_PREVIEW_LINK_CHECK','false').lower()=='true':
            from .chat_validation import check_preview_links
            try:check_preview_links()
            except Exception as error:print('CAMPAIGN_PREVIEW_LINK_CHECK_ERROR '+type(error).__name__,flush=True)
        if not os.getenv('DISPLAY') and os.getenv('CAMPAIGN_PROOF_MODE','preview_links')=='screenshots' and os.getenv('BROWSER_PROVIDER','local')=='local':
            for number in range(99,110):
                socket=Path('/tmp/.X11-unix/X'+str(number))
                if socket.exists():continue
                display=subprocess.Popen(['Xvfb',':'+str(number),'-screen','0','1440x1100x24','-nolisten','tcp','-ac'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                until=time.monotonic()+10
                while not socket.exists() and display.poll() is None and time.monotonic()<until:time.sleep(.1)
                if socket.exists():os.environ['DISPLAY']=':'+str(number);break
                display.terminate();display.wait(timeout=3);display=None
            if not display:raise RuntimeError('Virtual display could not start')
        from .chat_worker import main as worker_main
        worker_main()
    finally:
        if display:
            display.terminate()
            try:display.wait(timeout=3)
            except subprocess.TimeoutExpired:display.kill();display.wait()
        if path:Path(path).unlink(missing_ok=True)

if __name__=='__main__':main()
