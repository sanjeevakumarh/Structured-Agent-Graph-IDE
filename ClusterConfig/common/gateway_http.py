"""Authenticated client surface for the single launchd-managed gateway provider."""
import asyncio
import base64
import hmac
import json
import os
from pathlib import Path
import socket
import sys
import tempfile

from aiohttp import ClientSession, ClientTimeout, web


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


async def serve(config, host, port):
    provider = config['provider']
    bifrost = provider == 'bifrost'
    aliases = config['aliases']
    backend_port = free_port()
    base = f'http://127.0.0.1:{backend_port}'
    key = config['key']
    auth = {'Authorization': 'Bearer ' + key}
    if bifrost:
        auth = {'x-bf-vk': config['vk']}

    async def handle(request):
        supplied = request.headers.get('Authorization', '').encode()
        if not hmac.compare_digest(supplied, ('Bearer ' + key).encode()):
            raise web.HTTPUnauthorized()
        if request.method == 'GET' and request.path == '/v1/models':
            return web.json_response({'object': 'list', 'data': [
                {'id': alias, 'object': 'model', 'owned_by': 'cluster'} for alias in aliases]})
        if request.method != 'POST' or request.path not in ('/v1/chat/completions', '/v1/embeddings'):
            raise web.HTTPNotFound()
        try:
            body = await request.json()
            model = aliases[body['model']]
        except (KeyError, TypeError, ValueError):
            raise web.HTTPBadRequest(text='Invalid request or unknown model')
        body['model'] = model
        async with client.post(base + request.path, json=body, headers=auth,
                               allow_redirects=False) as backend:
            response = web.StreamResponse(status=backend.status, headers={
                'Content-Type': backend.headers.get('Content-Type', 'application/json')})
            await response.prepare(request)
            async for chunk in backend.content.iter_any():
                await response.write(chunk)
            return response

    # A private per-process DB prevents old dashboard state from overriding YAML.
    with tempfile.TemporaryDirectory(prefix='cluster-gateway-') as folder:
        path = Path(folder) / ('config.json' if bifrost else 'config.yaml')
        path.write_text(json.dumps(config['native']), encoding='utf-8')
        args = (['-app-dir', folder, '-log-level', 'warn', '-host', '127.0.0.1', '-port', str(backend_port)] if bifrost
                else ['--config', str(path), '--host', '127.0.0.1', '--port', str(backend_port)])
        proc = await asyncio.create_subprocess_exec(config['executable'], *args)
        try:
            async with ClientSession(timeout=ClientTimeout(total=1800)) as client:
                check = '/api/providers' if bifrost else '/v1/models'
                admin = auth if not bifrost else {'Authorization': 'Basic ' + base64.b64encode(
                    ('cluster:' + config['native']['governance']['auth_config']['admin_password']).encode()).decode()}
                for _ in range(300):
                    if proc.returncode is not None:
                        raise RuntimeError(f'{provider} exited ({proc.returncode})')
                    try:
                        async with client.get(base + check, headers=admin, timeout=3) as result:
                            if result.status == 200:
                                catalog = await result.json()
                                break
                    except (OSError, asyncio.TimeoutError):
                        pass
                    await asyncio.sleep(.2)
                else:
                    raise RuntimeError(f'{provider} startup timed out')
                if bifrost:
                    if {p['name'] for p in catalog['providers']} != set(config['native']['providers']):
                        raise RuntimeError('Bifrost provider inventory mismatch')
                elif not set(aliases).issubset({m['id'] for m in catalog['data']}):
                    raise RuntimeError('LiteLLM alias inventory mismatch')
                async with client.get(base + check, allow_redirects=False) as denied:
                    if denied.status not in (401, 403):
                        raise RuntimeError('Private provider accepted anonymous request')
                app = web.Application(client_max_size=64 * 1024**2)
                app.router.add_route('*', '/{rest:.*}', handle)
                runner = web.AppRunner(app, access_log=None)
                await runner.setup()
                try:
                    await web.TCPSite(runner, host, port).start()
                    raise RuntimeError(f'{provider} exited ({await proc.wait()})')
                finally:
                    await runner.cleanup()
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 8)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()


if __name__ == '__main__':
    import signal
    async def main():
        task = asyncio.current_task()
        if os.name == 'posix':
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        await serve(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2], int(sys.argv[3]))
    try:
        asyncio.run(main())
    except asyncio.CancelledError:
        pass
