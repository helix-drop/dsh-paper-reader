import concurrent.futures
import importlib.util
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
spec=importlib.util.spec_from_file_location('xai_adapter',Path(__file__).with_name('xai_subscription_adapter.py'));a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
class Response(io.BytesIO):
    def __init__(self,value,content_type='application/json'):
        super().__init__(value if isinstance(value,bytes) else json.dumps(value).encode());self.headers={'Content-Type':content_type}
class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.file=Path(self.temp.name)/'auth.json';self.file.write_text(json.dumps({'openai':{'keep':'fixture'},'xai':{'access':'fake-old','refresh':'fake-refresh','expires':0}}));self.calls=[]
    def tearDown(self):self.temp.cleanup()
    def store(self):
        def refresh(req,timeout):self.calls.append(req);return Response({'access_token':'fake-new','refresh_token':'fake-rotated','expires_in':3600})
        return a.OAuthStore(self.file,opener=refresh)
    def test_refresh_preserves_other_provider_and_permissions(self):
        self.assertEqual(self.store().token(),'fake-new');data=json.loads(self.file.read_text());self.assertEqual(data['openai'],{'keep':'fixture'});self.assertEqual(data['xai']['refresh'],'fake-rotated');self.assertEqual(os.stat(self.file).st_mode&0o777,0o600)
    def test_valid_token_skips_refresh(self):
        self.store().token();self.store().token();self.assertEqual(len(self.calls),1)
    def test_concurrent_refresh_runs_once(self):
        store=self.store()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:values=list(pool.map(lambda _:store.token(),range(8)))
        self.assertEqual(values,['fake-new']*8);self.assertEqual(len(self.calls),1)
    def test_failed_refresh_keeps_file_and_sanitizes_error(self):
        before=self.file.read_bytes()
        def fail(*args,**kwargs):raise urllib.error.HTTPError('https://auth.example',400,'fake-private-payload',{},io.BytesIO(b'fake-private-payload'))
        with self.assertRaises(a.LoginRequired) as error:a.OAuthStore(self.file,opener=fail).token()
        self.assertNotIn('fake-private-payload',str(error.exception));self.assertEqual(self.file.read_bytes(),before)
    def test_401_refreshes_once_then_retries(self):
        store=self.store();store.token();attempts=[]
        def upstream(req,timeout):
            attempts.append(req)
            if len(attempts)==1:raise urllib.error.HTTPError(req.full_url,401,'rejected',{},io.BytesIO(b'private'))
            return Response({'ok':True})
        a.Backend(store,opener=upstream).request('/models').close();self.assertEqual(len(attempts),2);self.assertEqual(len(self.calls),2)
    def test_429_does_not_retry_generation(self):
        attempts=[]
        def fail(req,timeout):attempts.append(req);raise urllib.error.HTTPError(req.full_url,429,'quota',{},io.BytesIO(b'private'))
        with self.assertRaises(RuntimeError):a.Backend(self.store(),opener=fail).request('/chat/completions',b'{}')
        self.assertEqual(len(attempts),1)
    def test_subscription_limit_does_not_refresh_or_retry(self):
        store=self.store();store.token();attempts=[]
        def fail(req,timeout):
            attempts.append(req);raise urllib.error.HTTPError(req.full_url,403,'limited',{},io.BytesIO(b'SuperGrok subscription limit'))
        with self.assertRaises(a.AccessLimited):a.Backend(store,opener=fail).request('/models')
        self.assertEqual(len(attempts),1);self.assertEqual(len(self.calls),1)
    def test_missing_login(self):
        self.file.write_text('{}')
        with self.assertRaises(a.LoginRequired):self.store().token()
        self.assertFalse(self.store().status()['configured'])
    def test_proxy_preserves_tool_stream_images_and_rejects_bad_auth(self):
        received=[];payload=b'data: {"choices":[{"delta":{"tool_calls":[{"id":"call1","function":{"name":"read","arguments":"{}"}}]}}]}\n\ndata: [DONE]\n\n'
        def upstream(req,timeout):received.append(json.loads(req.data));return Response(payload,'text/event-stream')
        server=a.Server(('127.0.0.1',0),a.Backend(self.store(),opener=upstream));thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();url='http://127.0.0.1:'+str(server.server_port)
        body={'model':'grok-4.7','messages':[{'role':'user','content':[{'type':'text','text':'fixture'},{'type':'image_url','image_url':{'url':'data:image/png;base64,AA=='}}]}],'tools':[{'type':'function','function':{'name':'read','parameters':{'type':'object'}}}],'stream':True,'reasoning_effort':'low'}
        try:
            req=urllib.request.Request(url+'/v1/chat/completions',data=json.dumps(body).encode(),headers={'Authorization':'Bearer xai-local'})
            with urllib.request.urlopen(req) as result:self.assertEqual(result.read(),payload)
            self.assertEqual(received,[body]);self.assertEqual(len(self.calls),1)
            with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(urllib.request.Request(url+'/v1/models'))
            self.assertEqual(error.exception.code,401);error.exception.close()
        finally:server.shutdown();server.server_close();thread.join()
    def test_dual_store_adopts_fresh_grok_token_and_syncs_opencode(self):
        grok_file=Path(self.temp.name)/'grok-auth.json'
        future_iso=a._format_iso_utc(int(time.time()*1000)+3600*1000)
        grok_file.write_text(json.dumps({a.GROK_AUTH_KEY:{'key':'grok-fresh','refresh_token':'grok-rt','expires_at':future_iso,'email':'u@example.com'}}))
        store=a.OAuthStore(self.file,grok_filename=grok_file,opener=lambda *a,**kw:self.fail('should not refresh'))
        self.assertEqual(store.token(),'grok-fresh')
        oc=json.loads(self.file.read_text());self.assertEqual(oc['xai']['access'],'grok-fresh');self.assertEqual(oc['xai']['refresh'],'grok-rt')
    def test_dual_store_fallback_refresh_syncs_both_files(self):
        grok_file=Path(self.temp.name)/'grok-auth.json'
        past_iso=a._format_iso_utc(int(time.time()*1000)-600*1000)
        grok_file.write_text(json.dumps({a.GROK_AUTH_KEY:{'key':'grok-old','refresh_token':'grok-valid-rt','expires_at':past_iso,'email':'keep@example.com'}}))
        self.file.write_text(json.dumps({'openai':{'keep':1},'xai':{'access':'oc-old','refresh':'oc-dead-rt','expires':int(time.time()*1000)-300*1000}}))
        seen=[]
        def opener(req,timeout):
            body=req.data.decode();seen.append(body)
            if 'oc-dead-rt' in body:raise urllib.error.HTTPError(req.full_url,400,'invalid_grant',{},io.BytesIO(b'invalid_grant'))
            return Response({'access_token':'rotated-access','refresh_token':'rotated-rt','expires_in':7200})
        store=a.OAuthStore(self.file,grok_filename=grok_file,opener=opener)
        self.assertEqual(store.token(),'rotated-access');self.assertEqual(len(seen),2)
        oc=json.loads(self.file.read_text());self.assertEqual(oc['xai']['access'],'rotated-access');self.assertEqual(oc['xai']['refresh'],'rotated-rt');self.assertEqual(oc['openai'],{'keep':1})
        gk=json.loads(grok_file.read_text())[a.GROK_AUTH_KEY];self.assertEqual(gk['key'],'rotated-access');self.assertEqual(gk['refresh_token'],'rotated-rt');self.assertEqual(gk['email'],'keep@example.com')
if __name__=='__main__':unittest.main()
