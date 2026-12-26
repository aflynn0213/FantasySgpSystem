#!/bin/bash
set -e  # Exit immediately if any command fails

echo "[*] Refreshing projections..."
python update_scripts/get_projections_stats.py --mode preseason
python main.py -b oopsy_pre -p oopsy_pre
#python main.py -b atc_pre -p oopsy_pre -a atc -sb
#python main.py -b atc_pre -p oopsy_pre -a atc -m points -sb

#echo "[*] Starting Flask app..."
#exec python app.py
