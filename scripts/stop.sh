#!/bin/bash
pkill -9 -f "main.py" 2>/dev/null
sleep 1
remaining=$(ps aux | grep "main.py" | grep -v grep | wc -l)
echo "Minerva Trader stopped. Remaining processes: $remaining"
