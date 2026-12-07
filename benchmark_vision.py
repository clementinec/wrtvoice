"""Run floor-plan, section and model-photo trials against the pilot API."""

import argparse
import json
from pathlib import Path
import time

import requests


TRIALS = [
    ("floor_plan", "How does the circulation connect the spaces visible in this floor plan? Ask about the decision behind one visible relationship."),
    ("section", "What vertical spatial relationship can you actually read from this section? Ask me about the rationale for it."),
    ("model_photo", "Ask why I made one visible massing choice in this photograph. Flag visual uncertainty where needed."),
]


def check(response):
    response.raise_for_status()
    return response.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("floor_plan", type=Path)
    parser.add_argument("section", type=Path)
    parser.add_argument("model_photo", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    results = []
    with requests.Session() as client:
        for kind, prompt in TRIALS:
            image = getattr(args, kind)
            session = check(client.post(f"{base}/api/sessions", json={}, timeout=15))["session_id"]
            started = time.perf_counter()
            with image.open("rb") as file:
                job = check(client.post(f"{base}/api/sessions/{session}/vision", files={"image": (image.name, file)},
                                        data={"text": prompt}, timeout=15))
            while time.perf_counter() - started < 240:
                status = check(client.get(base + job["status_url"], timeout=15))
                if status["status"] in {"complete", "failed"}:
                    saved = check(client.get(f"{base}/api/sessions/{session}", timeout=15))
                    results.append({"trial": kind, "image": image.name, "prompt": prompt,
                                    "latency_s": time.perf_counter() - started, "result": status,
                                    "image_persisted": any("image" in entry for entry in saved["conversation"])})
                    break
                time.sleep(1)
            else:
                raise TimeoutError(f"Timed out waiting for {kind} trial")
    print(json.dumps(results, indent=2, ensure_ascii=True))
    if any(result["result"]["status"] != "complete" or not result["image_persisted"] for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
