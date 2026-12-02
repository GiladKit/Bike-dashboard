#!/usr/bin/env python3
"""
check_ai.py - check the AI toolkit on the Pi and run it on a live camera frame.

Run it with the AI environment's Python (install.sh --ai creates it):

    /opt/bike-dashboard/ai/venv/bin/python /opt/bike-dashboard/ai/check_ai.py              # libraries + one frame
    /opt/bike-dashboard/ai/venv/bin/python /opt/bike-dashboard/ai/check_ai.py --no-camera  # libraries only
    /opt/bike-dashboard/ai/venv/bin/python /opt/bike-dashboard/ai/check_ai.py --model yolo.onnx --cam rear

Where the frames come from (the dashboard must be running):
  - video_mode "webrtc": MediaMTX's local RTSP stream  rtsp://127.0.0.1:8554/front  (and /rear)
  - video_mode "mjpeg":  the dashboard's snapshot      http://127.0.0.1:8080/snapshot/front
Reading a stream here does not disturb the viewers.

This is the starting point for your own AI: replace analyse() with a detector (people, cars,
lane lines...). With --model it loads any ONNX image model with an NCHW float input and prints
what comes out, so you can check that a model runs on the Pi and how fast.
"""
from __future__ import annotations

import argparse
import importlib
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def versions() -> None:
    print("AI toolkit:")
    for label, mod, attr in [("NumPy", "numpy", "__version__"), ("OpenCV", "cv2", "__version__"),
                             ("ONNX Runtime", "onnxruntime", "__version__"), ("Pillow", "PIL", "__version__"),
                             ("LiteRT (TFLite)", "ai_edge_litert", None), ("tflite-runtime", "tflite_runtime", "__version__")]:
        try:
            m = importlib.import_module(mod)
            print(f"  {label:16} {getattr(m, attr, 'installed') if attr else 'installed'}")
        except Exception:
            print(f"  {label:16} not installed")
    try:
        import onnxruntime as ort
        print("  ONNX providers  ", ", ".join(ort.get_available_providers()))
    except Exception:
        pass


def grab(cam: str):
    """One BGR frame from the dashboard (RTSP first, then the MJPEG snapshot)."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(f"rtsp://127.0.0.1:8554/{cam}", cv2.CAP_FFMPEG)
    ok, frame = cap.read() if cap.isOpened() else (False, None)
    cap.release()
    if ok:
        return frame, "RTSP (webrtc mode)"
    try:
        data = urllib.request.urlopen(f"http://127.0.0.1:8080/snapshot/{cam}", timeout=5).read()
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            return frame, "snapshot (mjpeg mode)"
    except Exception:
        pass
    return None, None


def analyse(frame) -> dict:
    """A tiny classic-vision example: brightness and how much detail (edges) the picture has."""
    import cv2
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 80, 160)
    return {"brightness": round(float(gray.mean()), 1), "edge_pixels_%": round(100.0 * float((edges > 0).mean()), 2)}


def run_onnx(model_path: str, frame) -> None:
    import cv2
    import numpy as np
    import onnxruntime as ort
    sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    _, _, h, w = [d if isinstance(d, int) else 640 for d in inp.shape]       # dynamic sizes -> 640
    x = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), (w, h)).astype(np.float32) / 255.0
    x = np.transpose(x, (2, 0, 1))[None]
    sess.run(None, {inp.name: x})                                           # warm-up
    t = time.perf_counter()
    outs = sess.run(None, {inp.name: x})
    ms = (time.perf_counter() - t) * 1000
    print(f"ONNX model {Path(model_path).name}: input {inp.name} {list(x.shape)}, {ms:.0f} ms per frame")
    for o, meta in zip(outs, sess.get_outputs()):
        print(f"  output {meta.name}: shape {list(np.shape(o))}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--cam", default="front", choices=["front", "rear"])
    ap.add_argument("--no-camera", action="store_true", help="only check the libraries")
    ap.add_argument("--model", help="an .onnx image model to try on the frame")
    args = ap.parse_args()
    versions()
    if args.no_camera:
        return
    frame, source = grab(args.cam)
    if frame is None:
        print(f"\nNo frame from the {args.cam} camera. Is the dashboard running?  systemctl status bike-dashboard")
        return
    out = HERE / f"last_{args.cam}.jpg"
    import cv2
    cv2.imwrite(str(out), frame)
    print(f"\n{args.cam} camera via {source}: {frame.shape[1]}x{frame.shape[0]}, {analyse(frame)}  -> saved {out}")
    if args.model:
        run_onnx(args.model, frame)


if __name__ == "__main__":
    main()
