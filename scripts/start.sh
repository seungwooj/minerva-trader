#!/bin/bash
cd "$(dirname "$0")/.."

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv .venv
fi

source .venv/bin/activate

pip install -q -r requirements.txt

if [ ! -f ".env" ]; then
    echo "ERROR: .env file not found. Copy .env.example to .env and fill in your credentials."
    exit 1
fi

# Kill any existing instances
pkill -9 -f "main.py" 2>/dev/null
sleep 1

echo "Starting Minerva Trader..."
python main.py 2>&1 | tee -a logs/minerva.log
