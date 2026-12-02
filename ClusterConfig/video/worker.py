"""Run with the worker's ComfyUI Python from its ClusterConfig checkout."""
import argparse
import fcntl
import json
import secrets
import sys
import time
from pathlib import Path

import av
from PIL import Image, ImageOps

sys.path.insert(0, str(Path.cwd() / 'common'))
from manage import api
from modes import ROOT, manifest
from video_suite import ENDPOINT, workflow

FPS = 16
SIZE = (512, 288)


def still(path):
    with Image.open(path) as im:
        return ImageOps.fit(ImageOps.exif_transpose(im).convert('RGB'), SIZE)


def source_segment(path, count, fps):
    # Sample by presentation time so variable-frame-rate phone clips keep their timing.
    images = []
    with av.open(str(path)) as source:
        stream = source.streams.video[0]
        origin = previous = None
        for frame in source.decode(stream):
            if frame.time is None:
                continue
            if origin is None:
                origin = frame.time
            now = frame.time - origin
            while previous is not None and len(images) / fps < now - 1e-6:
                images.append(previous)
                if len(images) == count:
                    return images
            im = frame.to_image().rotate(frame.rotation, expand=True)
            previous = ImageOps.pad(im.convert('RGB'), SIZE, color='black')
    if previous is None:
        raise ValueError(f'No decodable video frames in {path.name}')
    images.extend([previous] * (count - len(images)))
    return images


def render(photo, prompt, shot, base, run_id, assets, count):
    # Wan samples 4k+1 frames. Cap each inference at the original 41-frame batch.
    samples = min(41, 4 * ((count + 3) // 4) + 1)
    name = f'{run_id}-{shot}.png'
    photo.save(base / 'input' / name)
    graph, output = workflow(assets, 'i2v', *SIZE, samples, secrets.randbits(32))
    cond = next(n for n in graph.values() if n['class_type'] == 'WanImageToVideo')['inputs']
    graph[cond['start_image'][0]] = dict(class_type='LoadImage', inputs=dict(image=name))
    graph[cond['positive'][0]]['inputs']['text'] = prompt
    graph[output]['class_type'] = 'SaveImage'
    graph[output]['inputs']['filename_prefix'] = f'{run_id}/{shot}'
    job = api(ENDPOINT + '/prompt', payload={'prompt': graph})['prompt_id']
    print(f'{shot} queued: {job}', flush=True)
    for _ in range(7200):
        record = api(ENDPOINT + '/history/' + job).get(job)
        if record:
            if record['status']['status_str'] != 'success':
                raise RuntimeError(f'{shot} failed: {record["status"]}')
            frames = record['outputs'][output]['images']
            if len(frames) != samples:
                raise ValueError(f'Expected {samples} frames for {shot}, got {len(frames)}')
            return [still(base / 'output' / f['subfolder'] / f['filename']) for f in frames]
        time.sleep(1)
    raise TimeoutError(f'Check ComfyUI history for {job} before retrying.')


def encode(target, images, fps):
    with av.open(target, mode='w', format='mp4') as out:
        stream = out.add_stream('libx264', rate=fps)
        stream.width, stream.height = SIZE
        stream.pix_fmt = 'yuv420p'
        for im in images:
            for packet in stream.encode(av.VideoFrame.from_image(im)):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('folder', type=Path)
    args = p.parse_args()
    folder = args.folder.resolve()
    destination = folder / 'final-21s.mp4'
    if destination.exists():
        p.error('Move final-21s.mp4 before rendering another cut.')
    # Keep the managed mode stable for both queued shots and the final encode.
    lock = (ROOT / '.manage.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = json.loads((ROOT / 'config/mode-state.json').read_text())
    if state.get('mode') != 'video-abliterated':
        p.error('Select video-abliterated first.')
    base = Path(json.loads((ROOT / 'config/media-verified.json').read_text())['base'])
    assets = {'diffusion_models': {}, 'loras': {}}
    for item in manifest()['models']:
        if state['bundle'] in item['bundles']:
            group, filename = item['destination'].split('/', 1)
            if group in ('diffusion_models', 'loras'):
                assets[group][item['wan_stage']] = filename
            else:
                assets[group] = filename
    prompt = (folder / 'prompt.txt').read_text(encoding='utf-8-sig').strip()
    if not prompt:
        p.error('Write a prompt in prompt.txt.')
    sources = sorted(folder.glob('[0-9]*-*'))
    if not sources:
        p.error('no source')
    # Keep every input visible, even when a project exceeds the usual 336 frames.
    fps = max(FPS, (len(sources) + 20) // 21)
    total = 21 * fps

    def timeline():
        for index, path in enumerate(sources):
            count = (index + 1) * total // len(sources) - index * total // len(sources)
            if path.stem.endswith('-video'):
                yield from source_segment(path, count, fps)
            else:
                images = render(still(path), prompt, path.stem, base, folder.name, assets, count)
                for frame in range(count):
                    yield images[frame * (len(images) - 1) // max(1, count - 1)]

    tmp = folder / (folder.name + '.mp4')
    encode(str(tmp), timeline(), fps)
    with av.open(str(tmp)) as check:
        if sum(1 for _ in check.decode(video=0)) != total:
            raise RuntimeError('Unexpected encoded duration')
    tmp.rename(destination)
    print(destination)


if __name__ == '__main__':
    main()
