#!/bin/bash
set -e

echo "Running in-season job..."
#python update_scripts/update_stats.py
weeks=$(python -c "from datetime import datetime; print(min(26, (datetime.today() - datetime(2025, 3, 24)).days // 7))")
python main.py --period td --hitter-system atc --pitcher-system atc --weeks_completed "$weeks"
python main.py --period ros --hitter-system batx --pitcher-system oopsy --weeks_completed "$weeks"