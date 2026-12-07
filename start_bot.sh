#!/bin/bash

echo "=========================================="
echo "  Socratic Oracle - Startup Script"
echo "=========================================="
echo ""

export TEXT_BACKEND="${TEXT_BACKEND:-vllm}"
export VLLM_MODEL="${VLLM_MODEL:-Qwen/Qwen2.5-7B-Instruct}"
export VLLM_BASE_URL="${VLLM_BASE_URL:-http://127.0.0.1:8001/v1}"
export OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3:14b}"
export OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://127.0.0.1:11434}"
export WHISPER_MODEL="${WHISPER_MODEL:-small}"
export PRELOAD_WHISPER_MODEL="${PRELOAD_WHISPER_MODEL:-1}"
export HOST="${HOST:-127.0.0.1}"
export PORT="${PORT:-8000}"

# Activate virtual environment if it exists
if [ -d "venv" ]; then
    echo "Activating virtual environment..."
    source venv/bin/activate
    echo "✓ Virtual environment activated"
    echo ""
fi

# The application can still serve its pages if the model service is starting.
endpoint="${VLLM_BASE_URL}/models"
auth=()
if [ "${TEXT_BACKEND}" = "ollama" ]; then
    endpoint="${OLLAMA_BASE_URL}/api/tags"
elif [ -n "${VLLM_API_KEY:-}" ]; then
    auth=(-H "Authorization: Bearer ${VLLM_API_KEY}")
fi
if ! curl -fsS --max-time 5 "${auth[@]}" "$endpoint" > /dev/null; then
    echo "Model service unavailable at $endpoint. See DELIVERABLES.md for startup commands."
fi

# Check Python dependencies
echo ""
echo "Checking Python dependencies..."
if python3 -c "import fastapi, uvicorn, aiohttp, requests, PyPDF2, fitz; import multipart" 2>/dev/null; then
    echo "✓ Web/text dependencies installed"
else
    echo "✗ Missing dependencies!"
    echo ""
    echo "Please install dependencies:"
    echo "  pip install -r requirements_web.txt"
    exit 1
fi

if python3 -c "import whisper, speech_recognition, pyaudio, torch, numpy" 2>/dev/null; then
    echo "✓ Voice dependencies installed"
    if [ "${PRELOAD_WHISPER_MODEL}" = "1" ]; then
        echo "Preloading Whisper model (${WHISPER_MODEL})..."
        if python3 -c "import os, whisper; model=os.getenv('WHISPER_MODEL', 'small'); non_english=os.getenv('WHISPER_NON_ENGLISH', '0') == '1'; model_name = model if model == 'large' or non_english else model + '.en'; print(f'Loading Whisper model: {model_name}'); whisper.load_model(model_name); print('✓ Whisper model ready')"; then
            echo "✓ Whisper preload complete"
        else
            echo "⚠ Whisper preload failed; voice mode will try again when a voice session starts."
        fi
    else
        echo "Whisper preload skipped (PRELOAD_WHISPER_MODEL=0)."
    fi
else
    echo "Voice dependencies not found; text mode will still work."
    echo "Install requirements.txt or requirements_all.txt to enable voice mode."
fi

# Create necessary directories
mkdir -p conversations uploads static modules

echo ""
echo "=========================================="
echo "  Starting FastAPI Server..."
echo "=========================================="
echo ""
echo "Access the application at:"
echo "  http://${HOST}:${PORT}"
echo ""
echo "Press Ctrl+C to stop the server"
echo ""

# Start the server
python3 app.py
