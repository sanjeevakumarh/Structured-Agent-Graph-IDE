"""Optional native integration: BIFROST_TEST_BINARY must point to the pinned test binary."""
import asyncio
import json
import os
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.environ.get('BIFROST_TEST_BINARY'), 'set BIFROST_TEST_BINARY')
    async def test_bifrost(self):
        await self.exercise('bifrost')

    @unittest.skipUnless(os.environ.get('LITELLM_TEST_BINARY'), 'set LITELLM_TEST_BINARY')
    async def test_litellm(self):
        await self.exercise('litellm')

    async def exercise(self, provider):
        from aiohttp import ClientSession, web
        from gateway import render
        from gateway_http import free_port, serve
        upstream_port, port = free_port(), free_port()
        records = []
        async def worker(request):
            body = await request.json()
            records.append((request.path, request.headers.get('Authorization'), body))
            if request.path == '/v1/embeddings':
                return web.json_response({'object':'list','data':[{'object':'embedding','index':0,
                    'embedding':[0.25,0.75]}], 'model':body['model'],'usage':{'prompt_tokens':1,'total_tokens':1}})
            if request.path != '/v1/chat/completions':
                raise web.HTTPNotFound()
            if not body.get('stream'):
                return web.json_response({'id':'chatcmpl-1','created':1,'object':'chat.completion',
                    'model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'hello'},
                                                      'finish_reason':'stop'}]})
            chunk = {'id':'chatcmpl-1','created':1,'object':'chat.completion.chunk','model':body['model'],
                     'choices':[{'index':0,'delta':{'role':'assistant','tool_calls':[{'index':0,'id':'call_1',
                     'type':'function','function':{'name':'weather','arguments':'{}'}}]},'finish_reason':'tool_calls'}]}
            return web.Response(text='data: '+json.dumps(chunk)+'\n\ndata: [DONE]\n\n',content_type='text/event-stream')
        app = web.Application()
        app.router.add_post('/{rest:.*}',worker)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner,'127.0.0.1',upstream_port).start()
        base = f'http://127.0.0.1:{upstream_port}/v1'
        routes = {'node/model':dict(node='node',model='node/model',url=base,external=False),
                  'mac/embedding':dict(node='mac',model='qwen3-embedding:0.6b',url=base,external=True)}
        key = 'sk-'+'g'*40
        from manage import Cluster
        c = SimpleNamespace(provider=provider, c={'routes':routes},key=lambda k:key if k=='gateway' else 'test-worker')
        c.render_litellm = lambda: Cluster.render_litellm(c)
        with patch('gateway.executable',return_value=Path(os.environ[provider.upper()+'_TEST_BINARY'])):
            cfg=render(c)
        task = asyncio.create_task(serve(cfg,'127.0.0.1',port))
        url = f'http://127.0.0.1:{port}'
        try:
            async with ClientSession() as session:
                for _ in range(400):
                    if task.done(): await task
                    try:
                        async with session.get(url+'/v1/models') as r:
                            self.assertEqual(r.status,401)
                            break
                    except OSError: await asyncio.sleep(.1)
                from gateway import verify
                await asyncio.to_thread(verify,c,url)
                auth={'Authorization':'Bearer '+key}
                for path in ['/health','/api/providers','/api/session/login','/','/v1/chat/completions']:
                    async with session.get(url+path) as r: self.assertEqual(r.status,401)
                async with session.get(url+'/api/providers',headers=auth) as r: self.assertEqual(r.status,404)
                async with session.get(url+'/v1/models',headers=auth) as r:
                    self.assertEqual({m['id'] for m in (await r.json())['data']},set(routes))
                async with session.get(url+'/v1/models',headers={'Authorization':'Bearer incorrect'}) as r:
                    self.assertEqual(r.status,401)
                async with session.post(url+'/v1/chat/completions',headers=auth,json={
                    'model':'node/model','messages':[{'role':'user','content':'hello'}]}) as r:
                    self.assertEqual(r.status,200,await r.text())
                    self.assertEqual((await r.json())['choices'][0]['message']['content'],'hello')
                data={'model':'mac/embedding','input':'hello'}
                async with session.post(url+'/v1/embeddings',json=data,headers=auth) as r:
                    self.assertEqual(r.status,200,await r.text())
                    self.assertEqual((await r.json())['data'][0]['embedding'],[.25,.75])
                self.assertEqual(records[-1][2]['model'],'qwen3-embedding:0.6b')
                tools=[{'type':'function','function':{'name':'weather','parameters':{'type':'object','properties':{}}}}]
                data={'model':'node/model','messages':[{'role':'user','content':'weather?'}],'stream':True,'tools':tools}
                async with session.post(url+'/v1/chat/completions',json=data,headers=auth) as r:
                    stream=await r.text()
                    self.assertEqual(r.status,200,stream)
                    self.assertIn('weather',stream)
                    self.assertIn('[DONE]',stream)
                path, authorization, body=records[-1]
                self.assertEqual((path,authorization,body['model']),('/v1/chat/completions','Bearer test-worker','node/model'))
                self.assertEqual(body['tools'][0]['function']['name'],'weather')
        finally:
            task.cancel()
            try: await task
            except asyncio.CancelledError: pass
