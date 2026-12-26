#!/bin/bash
set -euo pipefail

echo "Running in-season job..."
python update_scripts/get_projections_stats.py --mode inseason
CURRENT_WEEK="${WEEKS_COMPLETED:-}"
if [ -z "$CURRENT_WEEK" ]; then
    : "${SEASON_START:?Set SEASON_START=YYYY-MM-DD or WEEKS_COMPLETED for this season}"
    CURRENT_WEEK=$(SEASON_START="$SEASON_START" python -c "import os; from datetime import date; print(max(0, min(26, (date.today() - date.fromisoformat(os.environ['SEASON_START'])).days // 7)))")
fi
python main.py -b atc_td -p atc_td -wk "$CURRENT_WEEK"
python main.py -b batx_ros -p oopsy_ros -wk "$CURRENT_WEEK"
