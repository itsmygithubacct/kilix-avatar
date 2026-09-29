"""Codex adapter tests with a fake CLI and private temporary storage."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'session'))
import kilix_avatar_codex as codex
from kilix_avatar_session import Request, Cancelled

class CodexTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.cli=self.root/'codex'
        self.cli.write_text('''#!/usr/bin/env python3
import json,sys,time,os
from pathlib import Path
prompt=sys.stdin.read()
Path('argv.json').write_text(json.dumps(sys.argv))
print(json.dumps({'type':'thread.started','thread_id':'12345678-1234-1234-1234-123456789abc'}),flush=True)
if 'BLOCK' in prompt: time.sleep(60)
print(json.dumps({'type':'item.started','item':{'type':'command_execution','command':'pwd'}}),flush=True)
print(json.dumps({'type':'item.completed','item':{'type':'command_execution','aggregated_output':os.getcwd(),'exit_code':0}}),flush=True)
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Ready to help.'}}),flush=True)
print(json.dumps({'type':'turn.completed'}),flush=True)
''');self.cli.chmod(0o700)
        self.catalog={'gpt-6-luna':['low','medium','high','xhigh','max'],'gpt-6-sol':['low','high','ultra']}
        self.patch=mock.patch.object(codex,'model_catalog',return_value=self.catalog);self.patch.start();self.addCleanup(self.patch.stop)
        self.env=mock.patch.dict(os.environ,{'GPU_TERMINAL_HOME':str(self.root/'storage')});self.env.start();self.addCleanup(self.env.stop)
        ready=mock.patch.object(codex,'credentials_ready',return_value=True);ready.start();self.addCleanup(ready.stop)
        self.backend=codex.CodexExec(self.root/'data',str(self.cli),False)
        self.messages=[{'role':'system','content':'system'},{'role':'user','content':'hello'}]

    def test_exec_resume_and_private_persistent_logs(self):
        self.assertEqual(list(self.backend.stream('codex',self.messages,Request())),['Ready to help.'])
        second=codex.CodexExec(self.root/'data',str(self.cli),False)
        self.assertEqual(list(second.stream('codex',self.messages,Request())),['Ready to help.'])
        argv=json.loads((second.workspace/'argv.json').read_text())
        self.assertIn('resume',argv);self.assertIn('gpt-6-luna',argv)
        self.assertIn('model_reasoning_effort="low"',argv)
        self.assertTrue((second.workspace/'memories/MEMORY.md').exists())
        for path in second.logs.iterdir(): self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)

    def test_new_chat_does_not_resume_old_thread_after_restart(self):
        list(self.backend.stream('codex',self.messages,Request()))
        self.backend.reset()
        second=codex.CodexExec(self.root/'data',str(self.cli),False)
        list(second.stream('codex',self.messages,Request()))
        self.assertNotIn('resume',json.loads((second.workspace/'argv.json').read_text()))

    def test_last_selection_and_explicit_startup_default(self):
        self.backend.setup();self.backend.configure('gpt-6-sol','ultra')
        second=codex.CodexExec(self.root/'data',str(self.cli),False);second.setup()
        self.assertEqual((second.model,second.effort),('gpt-6-sol','ultra'))
        second.save_default();second.configure('gpt-6-luna','low')
        third=codex.CodexExec(self.root/'data',str(self.cli),False);third.setup()
        self.assertEqual((third.model,third.effort),('gpt-6-sol','ultra'))
        with self.assertRaises(RuntimeError): third.configure('gpt-6-luna','ultra')

    def test_api_key_private_outside_workspace_not_in_logs(self):
        key='sk-test-private-123456789abcdef'
        codex.save_key(key)
        path=codex.credential_file()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        self.assertFalse(path.is_relative_to(self.backend.workspace))
        self.assertEqual(codex.credential_environment()['CODEX_API_KEY'],key)
        self.messages[-1]['content']='Do not repeat '+key
        list(self.backend.stream('codex',self.messages,Request()))
        self.assertFalse(any(key in p.read_text() for p in self.backend.logs.iterdir()))
        argv=json.loads((self.backend.workspace/'argv.json').read_text())
        self.assertFalse(any(key in x for x in argv))
        path.chmod(0o644)
        with self.assertRaises(RuntimeError): codex.credential_environment()

    def test_credential_file_rejects_symlink_fifo_and_shared_parent(self):
        key='sk-test-secret-123456789'
        codex.save_key(key);path=codex.credential_file()
        path.chmod(0o400)
        self.assertEqual(codex.credential_environment()['CODEX_API_KEY'],key)
        path.unlink();path.symlink_to(self.cli)
        with self.assertRaises(OSError): codex.credential_environment()
        path.unlink();os.mkfifo(path,0o600)
        with self.assertRaises(RuntimeError): codex.credential_environment()
        path.unlink();codex.save_key(key);path.parent.chmod(0o755)
        with self.assertRaises(RuntimeError): codex.credential_environment()

    def test_key_entry_never_falls_back_to_echo_or_a_repository(self):
        with mock.patch.object(sys.stdin,'isatty',return_value=False), mock.patch.object(codex.getpass,'getpass') as prompt:
            with self.assertRaises(RuntimeError): codex.hidden_key()
            prompt.assert_not_called()
        repo=self.root/'repo';repo.mkdir();(repo/'.git').mkdir()
        with mock.patch.dict(os.environ,{'GPU_TERMINAL_HOME':str(repo/'data')}):
            with self.assertRaises(RuntimeError): codex.save_key('example-key')
        for invalid in ('','abc def','abc\nxyz','abc\x1bdef'):
            with self.assertRaises(ValueError): codex.save_key(invalid)

    def test_hidden_first_run_key_wizard(self):
        import pty,select,signal
        home=self.root/'wizard';home.mkdir()
        bin_dir=home/'bin';bin_dir.mkdir()
        cli=bin_dir/'codex';cli.write_text('#!/bin/sh\nexit 0\n');cli.chmod(0o700)
        cache=home/'.codex';cache.mkdir()
        (cache/'models_cache.json').write_text(json.dumps({'models':[{'slug':'gpt-6-luna','visibility':'list','supported_reasoning_levels':[{'effort':'low'}]}]}))
        key='sk-wizard-hidden-123456789abcdef'
        env=dict(os.environ,HOME=str(home),CODEX_HOME=str(cache),GPU_TERMINAL_HOME=str(home/'data'),PATH=str(bin_dir)+':'+os.environ['PATH'])
        pid,master=pty.fork()
        if pid==0:
            os.execve(sys.executable,[sys.executable,str(Path(codex.__file__)),'--setup'],env)
        output=b'';stage=0;deadline=time.monotonic()+8
        try:
            while time.monotonic()<deadline:
                if not select.select([master],[],[],.1)[0]: continue
                try:data=os.read(master,65536)
                except OSError:break
                if not data:break
                output+=data
                if stage==0 and b'Choose:' in output: os.write(master,b'3\n');stage=1
                elif stage==1 and b'Enter cancels):' in output: os.write(master,(key+'\n').encode());stage=2
                elif stage==2 and b'Press Enter to close.' in output: os.write(master,b'\n');stage=3
            self.assertEqual(stage,3,output.decode(errors='replace'))
            self.assertNotIn(key.encode(),output)
            path=home/'data/kilix-avatar/credentials/openai-api-key'
            self.assertEqual(path.read_text().strip(),key)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        finally:
            os.close(master)
            try: os.kill(pid,signal.SIGTERM)
            except ProcessLookupError:pass
            os.waitpid(pid,0)

    def test_cancel_stops_process_and_does_not_save_thread(self):
        request=Request();self.messages[-1]['content']='BLOCK'
        timer=threading.Timer(.3,request.cancel);timer.start()
        started=time.monotonic()
        with self.assertRaises(Cancelled): list(self.backend.stream('codex',self.messages,request))
        timer.join();self.assertLess(time.monotonic()-started,3)
        self.assertIsNone(json.loads((self.backend.root/'thread.json').read_text())['id'])

if __name__=='__main__':unittest.main()
