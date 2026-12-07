"""Measure streamed request latency and aggregate output throughput."""

import argparse
import concurrent.futures
import json
import os
import statistics
import time

import requests


PROMPTS = [
    "Ask one probing question about an essay that argues for adaptive reuse over new construction.",
    "Ask one question about the evidence for a student's claim that courtyard access improves circulation.",
    "Ask one Socratic question about a trade-off between natural ventilation and acoustic privacy.",
    "Ask one open question about a student's decision to compare two case studies.",
]


def run_request(backend, url, model, prompt, max_tokens):
    messages = [{"role": "user", "content": prompt}]
    headers = {}
    payload = {"model": model, "messages": messages, "stream": True}
    if backend == "vllm":
        api_key = os.getenv("VLLM_API_KEY")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload.update(temperature=0, max_tokens=max_tokens, stream_options={"include_usage": True})
    else:
        payload["options"] = {"temperature": 0, "num_predict": max_tokens}

    started = time.perf_counter()
    first_token = None
    output_tokens = None
    finished = False
    with requests.post(url, json=payload, headers=headers, stream=True, timeout=(10, 180)) as response:
        response.raise_for_status()
        for raw in response.iter_lines(chunk_size=1):
            if not raw:
                continue
            if backend == "vllm":
                if not raw.startswith(b"data:"):
                    continue
                data = raw[5:].strip()
                if data == b"[DONE]":
                    finished = True
                    break
                event = json.loads(data)
                if event.get("error"):
                    raise RuntimeError("vLLM returned an error event")
                choices = event.get("choices", [])
                content = choices[0]["delta"].get("content") if choices else ""
                if event.get("usage"):
                    output_tokens = event["usage"]["completion_tokens"]
            else:
                event = json.loads(raw)
                if event.get("error"):
                    raise RuntimeError(event["error"])
                content = event.get("message", {}).get("content")
                if event.get("done"):
                    output_tokens = event.get("eval_count")
                    finished = True
            if content and first_token is None:
                first_token = time.perf_counter() - started
    if not finished or first_token is None or output_tokens is None:
        raise RuntimeError("The stream did not report completion, visible text and usage")
    return {"ttft_s": first_token, "latency_s": time.perf_counter() - started, "output_tokens": output_tokens}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("vllm", "ollama"))
    parser.add_argument("--url", required=True, help="Full /v1/chat/completions or /api/chat URL")
    parser.add_argument("--model", required=True)
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=128)
    args = parser.parse_args()
    if min(args.requests, args.concurrency, args.max_tokens) < 1:
        parser.error("request count, concurrency and max tokens must be positive")

    def sample(index):
        return run_request(args.backend, args.url, args.model, PROMPTS[index % len(PROMPTS)], args.max_tokens)

    sample(0)
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        samples = list(pool.map(sample, range(args.requests)))
    elapsed = time.perf_counter() - started
    print(json.dumps({
        "backend": args.backend,
        "model": args.model,
        "concurrency": args.concurrency,
        "max_tokens": args.max_tokens,
        "requests": args.requests,
        "ttft_median_s": statistics.median(sample["ttft_s"] for sample in samples),
        "latency_median_s": statistics.median(sample["latency_s"] for sample in samples),
        "requests_per_second": args.requests / elapsed,
        "output_tokens_per_second": sum(sample["output_tokens"] for sample in samples) / elapsed,
        "samples": samples,
    }, indent=2))


if __name__ == "__main__":
    main()
