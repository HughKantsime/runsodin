#!/usr/bin/env python3
"""Measure Vigil preprocessing and ONNX inference on synthetic camera frames, locally."""
import argparse
import math
import os
import platform
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import vigil_common as common


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'error: ' + ' '.join(message.splitlines()) + '\n')


def positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a positive integer') from None
    if number < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


def caller_counts(value):
    try:
        return [positive_int(item) for item in value.split(',')]
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError('use comma-separated positive integers') from None


def build_parser():
    parser = Parser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('--model', required=True, type=Path, default=argparse.SUPPRESS, help='local ONNX model')
    parser.add_argument('--frames', type=positive_int, default=200, help='total timed frames per caller count')
    parser.add_argument('--callers', type=caller_counts, default='1,2,4,8,16', help='concurrent callers to try')
    parser.add_argument('--interval', type=float, default=10, help='seconds between captures per printer')
    parser.add_argument('--width', type=positive_int, default=1280, help='camera frame width in pixels')
    parser.add_argument('--height', type=positive_int, default=720, help='camera frame height in pixels')
    parser.add_argument('--seed', type=int, default=1, help='random seed for synthetic frames')
    parser.add_argument('--threads', type=positive_int, default=common.INTRA_OP_NUM_THREADS,
                        help='CPU threads per ONNX operation')
    parser.add_argument('--json', type=Path, help='also write results to this file')
    return parser


def measure(infer, frames, callers, interval):
    """Start the callers together. Throughput uses elapsed time across all callers."""
    import numpy as np

    ready = threading.Barrier(callers)

    def run_caller(offset):
        samples = []
        infer(offset)  # untimed: this thread's first inference carries one-off set-up cost
        ready.wait(timeout=120)
        start = time.perf_counter()
        for index in range(offset, frames, callers):
            before = time.perf_counter()
            infer(index)
            samples.append((time.perf_counter() - before) * 1000)
        return start, time.perf_counter(), samples

    with ThreadPoolExecutor(max_workers=callers) as pool:
        starts, ends, batches = zip(*pool.map(run_caller, range(callers)))
    fps = frames / (max(ends) - min(starts))
    median, p95 = np.percentile([ms for batch in batches for ms in batch], [50, 95])
    return {'callers': callers, 'median_ms': float(median), 'p95_ms': float(p95),
            'fps': fps, 'printers': math.floor(interval * fps)}


def run(args):
    import numpy as np
    import onnxruntime as ort

    try:
        session, size = common.load_session(args.model, args.threads)
    except common.ToolError:
        raise
    except Exception as exc:  # ONNX Runtime raises several different errors for invalid files.
        raise common.ToolError(f'Cannot load --model {args.model.name} as an ONNX model') from exc
    name = session.get_inputs()[0].name
    # Pan down a seeded image one row per frame. Each view is distinct without
    # allocating hundreds of full frames or timing random number generation.
    rng = np.random.default_rng(args.seed)
    image = rng.integers(256, size=(args.height + args.frames - 1, args.width, 3), dtype=np.uint8)

    def infer(index):
        blob = common.preprocess(image[index:index + args.height], size)
        session.run(None, {name: blob})

    for _ in range(3):
        infer(0)

    results = []
    for callers in args.callers:
        row = measure(infer, args.frames, callers, args.interval)
        results.append(row)
        print(f"{callers} caller{'s' if callers != 1 else ''}: median {row['median_ms']:.6g} ms, "
              f"95th percentile {row['p95_ms']:.6g} ms, {row['fps']:.6g} frames per second, "
              f"printers one server can watch at a {args.interval:g} s interval: {row['printers']}")
        if row['p95_ms'] / 1000 > args.interval / 2:
            print('Warning: The 95th percentile exceeds half the interval. '
                  'Increase the interval or watch fewer printers.')

    if args.json:
        common.write_json(args.json, {
            'model': {'file': args.model.name, 'size_bytes': args.model.stat().st_size},
            'threads': args.threads, 'width': args.width, 'height': args.height,
            'frames': args.frames, 'seed': args.seed, 'interval_sec': args.interval,
            'onnxruntime_version': ort.__version__, 'machine': platform.machine(),
            'cpu_count': os.cpu_count(), 'results': results,
        })
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.frames < max(args.callers):
        parser.error('--frames must provide at least one frame per caller')
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error('--interval must be a positive number of seconds')
    if args.seed < 0:
        parser.error('--seed must be zero or greater')
    try:
        if not args.model.is_file():
            parser.error(f'--model file not found: {args.model.name}')
        if args.json and args.json.exists() and args.json.samefile(args.model):
            parser.error('--json must be a different file from --model')
        return run(args)
    except Exception as exc:  # Report file and inference errors on one line like argument errors.
        parser.error(f'Cannot run benchmark: {exc}')


if __name__ == '__main__':
    sys.exit(main())
