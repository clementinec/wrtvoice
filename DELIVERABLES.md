# Socratic Oracle work-trial deliverables

Rebuilt on upstream commit `4bca9e9`. The existing upload page, conversation page, text editor and server-microphone routes are retained. The new student-device voice design is outside this change.

## 1. vLLM migration

Install `requirements_web.txt` on the app host. Run the model service on a supported Linux GPU host with vLLM installed and model weights available. Set `VLLM_BASE_URL` if it is on a different host. The defaults below run the web app on port 8000 and the text service on 8001.

```sh
vllm serve Qwen/Qwen2.5-7B-Instruct --port 8001 --gpu-memory-utilization 0.45
python app.py
```

For a text-only GPU, increase the memory fraction after checking the actual device and expected concurrent context length. Configure `VLLM_MODEL` to match the ID published by the model server. `VLLM_API_KEY` is optional and is used only for model requests. `TEXT_BACKEND=ollama` preserves the upstream local setup when needed.

| Area | Ollama | vLLM |
| --- | --- | --- |
| Readiness and models | `GET /api/tags` | `GET /v1/models` |
| Chat requests | `POST /api/chat` with generation options in `options` | `POST /v1/chat/completions` with OpenAI-style messages, including `max_tokens` and `temperature` |
| Stream | NDJSON and `message.content` | SSE and `choices[0].delta.content`, with a terminal `[DONE]` |
| Loading | Pulled model selected by name and loaded on request | Model checkpoint loaded by the serving process at startup |

The app retains the upstream question-led and editor prompts, streamed page events and model selector. Existing compatibility keys such as `ollama_model` still appear on the browser-facing endpoints.

### Benchmark protocol

Use the same checkpoint family, comparable weight precision, machine, prompts, output budget and request counts for both engines. Record server versions, actual weight precision and GPU before interpreting any differences. Run both concurrency levels, one engine at a time, and archive the JSON output.

```sh
python benchmark_backends.py ollama --url http://127.0.0.1:11434/api/chat --model qwen2.5:7b --concurrency 1 > ollama-c1.json
python benchmark_backends.py vllm --url http://127.0.0.1:8001/v1/chat/completions --model Qwen/Qwen2.5-7B-Instruct --concurrency 1 > vllm-c1.json
```

Repeat at concurrency 4 and then at the observed pilot load. The harness discards a warm-up, times the first visible text and full completion, and compares server-reported output tokens divided by wall-clock batch time. Historical walkthrough figures have no checked-in matching streamed run. This checkout has no CUDA-capable model runtime, so comparable real measurements are pending.

## 2. Sessions, queue and initial capacity estimate

The browser uses a separate opaque cookie and conversation folder for each user. Older transcripts remain as files in their original location. New API sessions use an opaque ID and persist JSON independently in `conversations/pilot`. Existing browser voice opens the server's microphone and has one listener at a time.

| Endpoint | Contract |
| --- | --- |
| `POST /api/sessions` | Send JSON such as `{"pdf_context":"An optional excerpt"}`. Returns the session ID. |
| `GET /api/sessions/{id}` | Returns that session's persisted conversation. |
| `POST /api/sessions/{id}/turns` | Send `{"text":"My explanation"}`. Returns HTTP 202 and a status URL. |
| `GET /api/sessions/{id}/turns/{turn_id}` | Poll for queued position, running, complete with the answer, or failed. |
| `GET /admin/dashboard` | Shows recent active sessions, active inferences, queue depth and estimated wait. |

Text and vision API turns, the existing text and voice conversation routes, and PDF anchor inference share a FIFO admission limit. `MAX_CONCURRENT_INFERENCES` defaults to 10. An API session accepts one outstanding turn so responses cannot reorder. The session's committed history survives a restart. In-flight jobs and pollable status live in process. Run one web worker for this pilot. Place the app behind campus authentication with HTTPS, and restrict the admin route there. The API treats its opaque session ID as a capability and the app is designed for a trusted pilot network.

### Estimate for 250 students

Assume 20 simultaneous users in a deadline burst, one submission per user per 30 seconds, and 20% image turns. That is 0.67 request/s. At assumed service times of 4 s for text and 8 s for vision, the weighted mean is 4.8 s. Little's law gives roughly 3.2 in-flight requests on average. A five-slot initial test provides roughly 30% headroom under these assumptions. These numbers are planning inputs, with batching and tail latency to be measured on the assigned machine.

- **Start with one 80 GB GPU** for combined text and vision inference if ITS can allocate it for a persistent service. Both 7B models use roughly 28–32 GB total for half-precision weights before KV cache, image processing and runtime allocations. A 45% reservation per vLLM server leaves 8 GB on an 80 GB device. Run Whisper on CPU for the initial pilot where its measured latency allows.
- **If the service must use 40 GB GPUs**, request separate text and vision devices or evaluate quantized weights at the same acceptance thresholds. Verify the actual startup peak and GPU allocation with ITS before treating either configuration as deployable.
- **Tune using mixed load** at 1, 5, 10 and 20 concurrent users. Compare p95 queue wait and request latency, throughput, peak VRAM, failures and throughput with Whisper active. Keep initial deployment below the verified limit and increase it only after measuring.

HKU ITS describes centrally provided NVIDIA GPU research computing. The figures above assume hardware classes and do not establish capacity or interactive-service access. [HKU ITS research computing information](https://its.hku.hk/kb/information-technology-services-guide/)

## 3. Visual design critique

Start a separate vision endpoint, or set `VISION_BASE_URL`, `VISION_MODEL` and optionally `VISION_API_KEY` to an existing vLLM server.

```sh
vllm serve Qwen/Qwen2.5-VL-7B-Instruct --port 8002 --gpu-memory-utilization 0.45
```

Submit multipart image and optional text or a voice transcript to `POST /api/sessions/{id}/vision`. Accepted formats are PNG, JPEG and WebP. The route validates the bytes, submits a queued image-plus-text chat request, and returns the same pollable status URL as text. On success the image is referenced by an optional `image` object on the student turn. The response and attachment metadata are committed together. Text-only messages keep their prior shape.

| Candidate | Why include it in the model trial |
| --- | --- |
| Qwen2.5-VL 7B | First candidate for detailed drawings and small labels. The vLLM multimodal API accepts an image and text in one turn. |
| LLaVA 7B | Useful baseline for image-grounded questions and an option to compare with the earlier Ollama prototype. |
| InternVL | Additional candidate if the first model loses plan labels or section relationships at the available input resolution. Compare a similarly sized checkpoint. |

[Qwen2.5-VL-7B model card](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct) · [vLLM multimodal inputs](https://docs.vllm.ai/en/latest/features/multimodal_inputs/)

### Architectural model trial

```sh
python benchmark_vision.py floor-plan.png section.png model-photo.jpg > vision-trials.json
```

Use cleared images with known visible relationships. For each response, score spatial grounding, acknowledgement of uncertainty, and whether the question probes a design choice. For the plan, check circulation and adjacent zones. For the section, check level changes or vertical links. For the model photo, check that it distinguishes visible form from inferred intent. Run the script with each model and keep the responses alongside the scores.

The API and attachment persistence are verified with an injected model response. A real model run and architecture review on those three inputs remain pending.

## Checks and demo

```sh
python -m pip install pytest httpx
python -m pytest -q
```

For the live walkthrough, start the app and model services, open the existing site and send a text turn, open the dashboard while two API clients queue work at a cap of one, then submit a plan with a student's rationale and inspect the saved JSON. Show measured benchmark output and critique examples when the GPU runs are available.

Earlier work identified in the local branch credits Samanyu Gaur with the vLLM migration and capacity methodology, and Akshay with session and dashboard implementation and the visual critique extension. The rebuilt implementation was based on upstream and informed by those contributions.
