"""Short native Wan renders using only assets from the selected ComfyUI bundle."""
import time
from urllib.parse import urlencode

from manage import api
from modes import idle, manifest, require

ENDPOINT = 'http://127.0.0.1:8188'


def workflow(assets, family, width, height, frames, seed, review=False):
    graph = {}

    def add(kind, **inputs):
        key = str(len(graph) + 1)
        graph[key] = dict(class_type=kind, inputs=inputs)
        return [key, 0]

    vae = add('VAELoader', vae_name=assets['vae'])
    clip = add('CLIPLoader', clip_name=assets['text_encoders'], type='wan', device='default')
    positive = add('CLIPTextEncode', clip=clip, text='A blue ball rolls slowly across a yellow floor.')
    negative = add('CLIPTextEncode', clip=clip, text='blurry')
    shape = dict(width=width, height=height, length=frames, batch_size=1)
    if family == 'ti2v':
        latent = add('Wan22ImageToVideoLatent', vae=vae, **shape)
    elif family == 'i2v':
        image = add('EmptyImage', width=width, height=height, batch_size=1, color=0x3080D0)
        cond = add('WanImageToVideo', positive=positive, negative=negative, vae=vae, start_image=image, **shape)
        positive, negative, latent = cond, [cond[0], 1], [cond[0], 2]
    else:
        latent = add('EmptyHunyuanLatentVideo', **shape)

    stages = ['single'] if family == 'ti2v' else ['high', 'low']
    for i, stage in enumerate(stages):
        key = family + '_' + stage
        model = add('UNETLoader', unet_name=assets['diffusion_models'][key], weight_dtype='default')
        adapter = assets['loras'].get(key)
        if adapter:
            model = add('LoraLoaderModelOnly', model=model, lora_name=adapter, strength_model=1.0)
        model = add('ModelSamplingSD3', model=model, shift=5.0)
        latent = add('KSamplerAdvanced', model=model, positive=positive, negative=negative, latent_image=latent,
                     add_noise='enable' if i == 0 else 'disable', noise_seed=seed, steps=4,
                     cfg=1.0 if adapter else 4.0, sampler_name='euler', scheduler='simple',
                     start_at_step=2*i, end_at_step=2 if len(stages)==2 and i==0 else 4,
                     return_with_leftover_noise='enable' if len(stages)==2 and i==0 else 'disable')
    decoded = add('VAEDecode', samples=latent, vae=vae)
    if review:
        output = add('SaveAnimatedWEBP', images=decoded, filename_prefix='review/' + family,
                     fps=8.0, lossless=False, quality=90, method='default')
    else:
        output = add('PreviewImage', images=decoded)
    return graph, output[0]


def render_trials(selection, calibrating, review=False):
    assets = {'diffusion_models': {}, 'loras': {}}
    for item in manifest()['models']:
        if item['destination'] not in selection['models']:
            continue
        group, filename = item['destination'].split('/', 1)
        if group in ('vae', 'text_encoders'):
            assets[group] = filename
        elif group in ('diffusion_models', 'loras'):
            require('wan_stage' in item, 'Missing Wan test stage for ' + filename)
            assets[group][item['wan_stage']] = filename
    families = sorted({stage.split('_')[0] for stage in assets['diffusion_models']})
    require(families and set(families) <= {'ti2v', 'i2v', 't2v'}, 'Unsupported Wan workflow family')
    shapes = [(320, 192, 17 if review else 5)]
    if calibrating:
        # Small shapes catch breakage fast; the repeated 832x480x81 pair is the real 5 s clip
        # (first run includes the expert swap, second is the warm number to compare nodes).
        shapes.extend([(320, 192, 9), (480, 320, 9), (832, 480, 81), (832, 480, 81)])
    for family in families:
        for run, (width, height, frames) in enumerate(shapes):
            repeat = shapes[:run].count((width, height, frames)) + 1
            idle(False, True, '', '')
            # A fresh seed forces sampling even if ComfyUI cached an earlier smoke test.
            seed = time.time_ns() % (2**32)
            graph, output = workflow(assets, family, width, height, frames, seed, review=review)
            started = time.monotonic()
            job = api(ENDPOINT + '/prompt', payload={'prompt': graph})['prompt_id']
            print(f'ComfyUI {family} {width}x{height}x{frames}: {job}', flush=True)
            while time.monotonic() - started < 1800:
                history = api(ENDPOINT + '/history/' + job).get(job)
                if history:
                    require(history['status']['status_str'] == 'success', f'ComfyUI job {job} failed: {history["status"]}')
                    images = history['outputs'].get(output, {}).get('images', [])
                    if review:
                        require(len(images) == 1 and images[0].get('type') == 'output' and
                                images[0]['filename'].lower().endswith('.webp'), 'Missing animated review output')
                        preview = '/view?' + urlencode({k: images[0][k] for k in ('filename', 'subfolder', 'type')})
                    else:
                        require(len(images) == frames, f'Job {job}: expected {frames} decoded frames, got {len(images)}')
                    break
                time.sleep(1)
            else:
                raise RuntimeError(f'Job {job} timed out; inspect its queue before retrying')
            yield dict(model=selection['bundles'][0], family=family, width=width, height=height, frames=frames, repeat=repeat,
                       steps=4, seed=seed, prompt_id=job, seconds=round(time.monotonic()-started, 2), passed=True, **({'preview': preview} if review else {}))
