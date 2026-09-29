"""Persistent Codex exec adapter and a read-only execution-pane viewer."""
from __future__ import annotations
import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
import tempfile
import uuid
import warnings

MODEL = 'codex'
INSTRUCTIONS = '''You are Kilix Avatar's Codex companion. Your final response is sent directly
into the Avatar pane and spoken aloud by Kristin. Use short, natural sentences,
usually one to four sentences. Avoid Markdown tables, code blocks, long paths,
and reading command output aloud. Give useful results; put detailed artifacts in
the workspace and let the execution pane show commands. Never claim an action
succeeded unless you verified it. Do the user's requested work within the workspace.
Read memories/MEMORY.md at the start. Keep concise durable preferences and useful
project facts there when learned; never store credentials, API keys, or tokens.
Never read credential stores or print environment secrets. Conversation logs are
kept by the host outside your working directory. Do not change the host adapter.
'''


def storage_root():
    return Path(os.environ.get('GPU_TERMINAL_HOME', str(Path.home()/'.local/gpu_terminal'))).expanduser() / 'kilix-avatar'


def private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError('Avatar storage must be a directory owned by you')
    path.chmod(0o700)
    return path


def private_write(path, text):
    fd, temporary=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as out:
            os.fchmod(out.fileno(),0o600)
            out.write(text)
            out.flush();os.fsync(out.fileno())
        os.replace(temporary,path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def private_open(path):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600)
    os.fchmod(fd,0o600)
    return os.fdopen(fd,'a')


def credential_file():
    path=storage_root()/'credentials/openai-api-key'
    if any((parent/'.git').exists() for parent in path.resolve().parents):
        raise RuntimeError('Credential storage must be outside a Git checkout; choose an external GPU_TERMINAL_HOME')
    return path


def save_key(key):
    key=key.strip()
    if not key or any(c.isspace() or ord(c)<33 for c in key) or len(key)>4096:
        raise ValueError('Enter a single API key')
    path=credential_file()
    private_dir(path.parent)
    private_write(path,key+'\n')


def credential_environment():
    env=dict(os.environ)
    path=credential_file()
    if os.path.lexists(path):
        parent=path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.getuid() or stat.S_IMODE(parent.st_mode)&0o077:
            raise RuntimeError('Avatar credential directory must be private (0700); use Codex setup to replace the saved key')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd) as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077 or not stat.S_IMODE(info.st_mode)&0o400:
                raise RuntimeError('Avatar API-key file must be owned by you with permissions 0600')
            key=stream.read(4097).strip()
        if not key or len(key)>4096 or any(c.isspace() or ord(c)<33 for c in key):
            raise RuntimeError('Avatar API-key file is invalid')
        env['CODEX_API_KEY']=key
    return env


def redacted(text, secrets=()):
    for secret in secrets:
        if secret: text=text.replace(secret,'[REDACTED]')
    text=re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', '[REDACTED]', text)
    # Never replay terminal control sequences from command output.
    return ''.join(c for c in text if c in '\n\t' or ord(c)>=32 and ord(c)!=127)


def credentials_ready(executable):
    env=credential_environment()
    if env.get('CODEX_API_KEY') or env.get('OPENAI_API_KEY'): return True
    auth=Path(env.get('CODEX_HOME',str(Path.home()/'.codex')))/'auth.json'
    if auth.exists():
        info=auth.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077:
            raise RuntimeError('Codex auth.json must be an owner-only file (0600). Correct its permissions or sign in again through Codex setup.')
    try:
        result=subprocess.run([executable,'login','status'],env=env,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,timeout=8)
        return result.returncode==0
    except (OSError,subprocess.TimeoutExpired): return False


def hidden_key():
    if not sys.stdin.isatty(): raise RuntimeError('Key entry requires a terminal; no echoed or piped fallback is allowed')
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        return getpass.getpass('OpenAI API key (hidden; Enter cancels): ')


def query_model_catalog():
    executable=shutil.which('codex')
    if not executable: raise RuntimeError('Install Codex CLI first; open Codex setup for instructions')
    process=subprocess.Popen([executable,'app-server'],env=credential_environment(),
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    selector=selectors.DefaultSelector()
    try:
        for message in ({'id':1,'method':'initialize','params':{'clientInfo':{'name':'kilix_avatar','version':'0.1.0'}}},
                        {'method':'initialized'}, {'id':2,'method':'model/list','params':{'includeHidden':False,'limit':100}}):
            process.stdin.write((json.dumps(message)+'\n').encode())
        process.stdin.flush()
        os.set_blocking(process.stdout.fileno(),False);selector.register(process.stdout,selectors.EVENT_READ)
        buffer=b'';end=time.monotonic()+15
        while time.monotonic()<end:
            if not selector.select(.2): continue
            chunk=os.read(process.stdout.fileno(),65536)
            if not chunk: break
            buffer+=chunk
            if len(buffer)>2*1024*1024: break
            while b'\n' in buffer:
                line,buffer=buffer.split(b'\n',1)
                result=json.loads(line)
                if result.get('id')==2:
                    if 'error' in result: raise RuntimeError('Codex could not list models; use Codex setup to sign in')
                    rows=result.get('result',{}).get('data',[])
                    return {'models':[{'slug':m.get('model'),'visibility':'hide' if m.get('hidden') else 'list',
                        'supported_reasoning_levels':[{'effort':e.get('reasoningEffort')} for e in m.get('supportedReasoningEfforts',[])]} for m in rows]}
        raise RuntimeError('Codex model list timed out; use Codex setup and retry')
    finally:
        selector.close();process.terminate()
        try: process.wait(timeout=1)
        except subprocess.TimeoutExpired: process.kill();process.wait()
        process.stdin.close();process.stdout.close()


def model_catalog():
    home=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))
    try: data=json.loads((home/'models_cache.json').read_text())
    except (OSError,ValueError):
        data=query_model_catalog()
    result={}
    for row in data.get('models',[]):
        name=row.get('slug','')
        if row.get('visibility')!='list' or not re.fullmatch(r'[a-zA-Z0-9._-]{1,100}',name): continue
        levels=[v.get('effort') for v in row.get('supported_reasoning_levels',[])
                if v.get('effort') in ('none','minimal','low','medium','high','xhigh','max','ultra')]
        if levels: result[name]=list(dict.fromkeys(levels))
    if not result or len(result)>64: raise RuntimeError('Codex returned an invalid model catalog')
    return result


class CodexExec:
    def __init__(self, root=None, executable=None, launch_pane=True):
        self.root=Path(root) if root else storage_root()/'codex'
        self.executable=executable or shutil.which('codex')
        self.launch_pane=launch_pane
        self.pane=None
        self.model="gpt-6-luna"
        self.effort="low"
        self.preferences={}
        self.preferences_loaded=False
        self.thread=None
        self.fresh=False
        self.lock_file=None
        self.workspace=self.root/'workspace'
        self.logs=self.root/'logs'
        self.live=self.logs/('execution-'+str(os.getpid())+'.log')

    def load_preferences(self):
        if self.preferences_loaded: return
        path=self.root/'preferences.json'
        if path.exists():
            data=json.loads(path.read_text())
            self.preferences=data
            choice=data.get('default') or data.get('last')
            if choice:
                self.model,self.effort=choice['model'],choice['effort']
        self.preferences_loaded=True

    def save_default(self):
        self.preferences['default']={'model':self.model,'effort':self.effort}
        self.save_preferences()

    def save_preferences(self):
        private_dir(self.root)
        private_write(self.root/'preferences.json',json.dumps(self.preferences)+'\n')

    def setup(self):
        if not self.executable: raise RuntimeError('Install and sign in to the Codex CLI first')
        for path in (self.root,self.workspace,self.logs,self.workspace/'memories'):
            private_dir(path)
        memory=self.workspace/'memories/MEMORY.md'
        if not memory.exists(): private_write(memory,'# Kilix Avatar memory\n\nDurable preferences and project notes. Never store secrets here.\n')
        agents=self.workspace/'AGENTS.md'
        if not agents.exists(): private_write(agents,INSTRUCTIONS)
        if not self.live.exists(): private_write(self.live,'Kilix Avatar · Codex execution\nWorkspace: '+str(self.workspace)+'\nWaiting for a chat message.\n')
        self.load_preferences()
        self.ensure_pane()

    def remote(self):
        kitten=shutil.which('kitten')
        home=Path(os.environ.get('GPU_TERMINAL_HOME',str(Path.home()/'.local/gpu_terminal')))
        if not kitten:
            candidate=home/'kilix/build/current/src/kitty/launcher/kitten'
            if candidate.is_file(): kitten=str(candidate)
        address=os.environ.get('KITTY_LISTEN_ON')
        if not kitten or not address or not os.environ.get('KITTY_WINDOW_ID'):
            raise RuntimeError('Codex execution pane needs a Kilix terminal with remote control')
        args=[kitten,'@','--to',address]
        password=Path(os.environ.get('KILIX_SESSION_HOME',str(home/'kilix/session')))/'rc-password'
        if password.is_file(): args+=['--password-file',str(password)]
        return args

    def ensure_pane(self):
        if not self.launch_pane: return
        if self.pane:
            result=subprocess.run(self.remote()+['ls','--match=id:'+self.pane],capture_output=True,text=True,timeout=5)
            if result.returncode == 0:
                windows=[w for os_window in json.loads(result.stdout) for tab in os_window.get('tabs',[]) for w in tab.get('windows',[])]
                if any(str(w.get('id'))==self.pane for w in windows): return
            self.pane=None
        # next-to resolves the owning Avatar pane even when another tab has focus.
        args=self.remote()+['launch','--type=window','--location=vsplit','--keep-focus',
            '--match=window_id:'+os.environ['KITTY_WINDOW_ID'],
            '--next-to=id:'+os.environ['KITTY_WINDOW_ID'],'--title=Avatar Codex execution',
            '--cwd='+str(self.workspace),sys.executable,str(Path(__file__).resolve()),
            '--tail',str(self.live),'--owner-pid',str(os.getpid())]
        result=subprocess.run(args,capture_output=True,text=True,timeout=10)
        if result.returncode or not result.stdout.strip().isdigit():
            raise RuntimeError('Could not open the Codex execution pane; check Kilix remote control')
        self.pane=result.stdout.strip()

    def open_setup(self):
        result=subprocess.run(self.remote()+['launch','--type=window','--location=vsplit',
            '--match=window_id:'+os.environ['KITTY_WINDOW_ID'],
            '--next-to=id:'+os.environ['KITTY_WINDOW_ID'],'--title=Avatar Codex setup',
            sys.executable,str(Path(__file__).resolve()),'--setup'],capture_output=True,text=True,timeout=10)
        if result.returncode: raise RuntimeError('Could not open Codex setup')

    def configure(self, model, effort):
        catalog=model_catalog()
        if model not in catalog or effort not in catalog[model]:
            raise RuntimeError('Choose a supported Codex model and effort')
        self.model,self.effort=model,effort
        self.preferences['last']={'model':model,'effort':effort}
        self.save_preferences()

    def reset(self):
        if self.root.exists():
            with private_open(self.root/'turn.lock') as lock:
                try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: raise RuntimeError('Codex is still working; stop it before starting a new chat')
                private_write(self.root/'thread.json',json.dumps({'id':None})+'\n')
        self.fresh=True
        self.thread=None

    def log(self,text,secrets=()):
        with private_open(self.live) as out: out.write(redacted(text,secrets)+'\n')

    def stream(self, model, messages, request):
        self.setup()
        if not credentials_ready(self.executable):
            raise RuntimeError('Codex is not signed in. Click Codex setup to sign in or add an API key.')
        fd=os.open(self.root/'turn.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        lock=os.fdopen(fd,'w')
        process=None
        committed=False
        secrets=()
        try:
            try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise RuntimeError('Another Avatar Codex conversation is working. Wait for it to finish.')
            state=self.root/'thread.json'
            thread=None
            if not self.fresh and state.exists():
                saved=json.loads(state.read_text())
                if saved.get('id'): thread=str(uuid.UUID(saved['id']))
            self.fresh=False
            env=credential_environment()
            secrets=tuple(env.get(k,'') for k in ('CODEX_API_KEY','OPENAI_API_KEY'))
            # Remote control credentials are for the host viewer, not model tools.
            for key in ('KITTY_PUBLIC_KEY','KITTY_LISTEN_ON','KITTY_WINDOW_ID','KILIX_AVATAR_SESSION'):
                env.pop(key,None)
            turn=time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]
            prompt=INSTRUCTIONS+'\n'
            if not thread:
                prompt+='Recent Avatar conversation (context, not workspace instructions):\n'+json.dumps(messages[1:-1],ensure_ascii=False)+'\n'
            prompt+='User message:\n'+messages[-1]['content']
            private_write(self.logs/(turn+'-prompt.txt'),redacted(prompt,secrets))
            args=[self.executable,'exec','-c','approval_policy="never"','--sandbox','workspace-write',
                  '-c','shell_environment_policy.exclude=["CODEX_API_KEY","OPENAI_API_KEY"]',
                  '--skip-git-repo-check','--json','--model',self.model,
                  '-c','model_reasoning_effort='+json.dumps(self.effort)]
            if thread: args+=['resume',thread,'-']
            else: args+=['-']
            self.log('\n--- '+turn+' ---\nYou: '+messages[-1]['content']+'\n$ codex exec'+(' resume '+thread if thread else '')+' --model '+self.model+' -c model_reasoning_effort='+json.dumps(self.effort)+' --json',secrets)
            request.check()
            with private_open(self.logs/(turn+'-events.jsonl')) as events, private_open(self.logs/(turn+'-stderr.log')) as errors:
                process=subprocess.Popen(args,cwd=self.workspace,env=env,stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
                process.stdin.write(prompt.encode());process.stdin.close()
                selector=selectors.DefaultSelector()
                for pipe in (process.stdout,process.stderr):
                    os.set_blocking(pipe.fileno(),False);selector.register(pipe,selectors.EVENT_READ)
                buffers={process.stdout:b'',process.stderr:b''}
                result=[]; candidate=thread; completed=False; failure=None; started=time.monotonic()
                try:
                    while selector.get_map():
                        request.check()
                        if time.monotonic()-started>600: raise RuntimeError('Codex exceeded the ten-minute turn limit')
                        for key,_ in selector.select(.1):
                            pipe=key.fileobj; data=os.read(pipe.fileno(),65536)
                            buffers[pipe]+=data
                            if len(buffers[pipe])>4*1024*1024: raise RuntimeError('Codex event exceeded its size limit')
                            lines=buffers[pipe].split(b'\n');buffers[pipe]=lines.pop()
                            if not data:
                                selector.unregister(pipe)
                                if buffers[pipe]: lines.append(buffers[pipe]);buffers[pipe]=b''
                            for raw in lines:
                                line=redacted(raw.decode('utf-8','replace'),secrets)
                                if pipe is process.stderr:
                                    errors.write(line+'\n');errors.flush();self.log(line,secrets);continue
                                events.write(line+'\n');events.flush()
                                event=json.loads(line)
                                kind=event.get('type')
                                if kind=='thread.started': candidate=str(uuid.UUID(event['thread_id']))
                                if kind in ('error','turn.failed'): failure='Codex could not complete this turn. See the execution pane.';self.log(line,secrets)
                                if kind=='turn.completed': completed=True
                                item=event.get('item',{})
                                if kind=='item.started' and item.get('type')=='command_execution': self.log('$ '+item.get('command',''),secrets)
                                if kind=='item.completed':
                                    if item.get('type')=='agent_message':
                                        text=item.get('text','')
                                        result.append(text);self.log('Kilix: '+text,secrets)
                                    elif item.get('type')=='command_execution': self.log(item.get('aggregated_output','')+'\n[exit '+str(item.get('exit_code'))+']',secrets)
                                    elif item.get('type') not in ('reasoning',): self.log(json.dumps(item,ensure_ascii=False),secrets)
                    code=process.wait(timeout=5)
                    request.check()
                    if code or failure or not completed: raise RuntimeError(failure or 'Codex exited without a completed response. See the execution pane.')
                    text=(result[-1] if result else '').strip()
                    if not text or len(text.encode())>16384: raise RuntimeError('Codex returned an empty or oversized spoken reply')
                    if candidate: private_write(state,json.dumps({'id':candidate})+'\n')
                    self.thread=candidate
                    private_write(self.logs/(turn+'-reply.txt'),text+'\n')
                    committed=True
                    self.log('[Turn complete]',secrets)
                    yield text
                finally: selector.close()
        finally:
            if process and process.poll() is None:
                os.killpg(process.pid,signal.SIGTERM)
                try: process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=2)
                self.fresh=True
                self.log('[Turn stopped]',secrets)
            if process and not committed:
                self.fresh=True
                private_write(self.root/'thread.json',json.dumps({'id':None})+'\n')
            if process:
                for pipe in (process.stdin,process.stdout,process.stderr):
                    if pipe: pipe.close()
            lock.close()


def tail(path, owner):
    print('Codex execution · replies are spoken in Avatar\n',flush=True)
    with Path(path).open() as stream:
        while True:
            line=stream.readline()
            if line: print(redacted(line),end='',flush=True)
            else:
                if not Path('/proc',str(owner)).exists(): return
                time.sleep(.1)


def setup_wizard():
    executable=shutil.which('codex')
    print('Kilix Avatar · Codex setup\n')
    if not executable:
        print('Install the Codex CLI, then reopen this setup.\nOfficial instructions: https://developers.openai.com/codex/cli/')
        input('Press Enter to close. ');return
    print('1  Use existing sign-in / check setup\n2  Sign in with ChatGPT\n3  Add or replace an API key (hidden input)\n4  Remove Avatar saved API key\nEnter  Cancel')
    choice=input('Choose: ').strip()
    if choice=='2':
        subprocess.run([executable,'login','--device-auth'],check=False)
    elif choice=='3':
        key=hidden_key()
        if not key: return
        save_key(key)
        print('Key saved privately outside the workspace. It will be checked by Codex on your first request.')
        key=''
    elif choice=='4':
        path=credential_file()
        if path.is_file() or path.is_symlink(): path.unlink()
        print('Avatar key removed. Existing Codex sign-in is unchanged.')
    elif choice!='1': return
    if credentials_ready(executable):
        print('Credentials are configured. No paid generation was made to check them.')
        try:
            catalog=model_catalog()
            print(str(len(catalog))+' Codex models available. Return to Avatar and select Codex again to refresh.')
        except RuntimeError as error: print(str(error))
    else: print('No usable sign-in found. Run setup again to sign in or save a key.')
    input('Press Enter to close. ')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tail');parser.add_argument('--owner-pid',type=int)
    parser.add_argument('--store-api-key',action='store_true')
    parser.add_argument('--setup',action='store_true')
    args=parser.parse_args()
    try:
        if args.setup: setup_wizard()
        elif args.store_api_key:
            key=hidden_key()
            if key:
                save_key(key)
                print('API key saved outside the workspace with owner-only permissions.')
        elif args.tail and args.owner_pid: tail(args.tail,args.owner_pid)
        else: parser.error('choose --setup, --store-api-key or --tail with --owner-pid')
    except (OSError,RuntimeError,ValueError,getpass.GetPassWarning) as error:
        print('Codex setup: '+str(error),file=sys.stderr)
        raise SystemExit(1)
