#!/bin/bash
set -e  # Exit immediately if any command fails

echo "[*] Refreshing projections..."
python main.py --period pre --hitter-system oopsy --pitcher-system oopsy --refresh-projections
#python main.py -b atc_pre -p oopsy_pre -a atc -sb
#python main.py -b atc_pre -p oopsy_pre -a atc -m points -sb

#echo "[*] Starting Flask app..."
#exec python app.py
