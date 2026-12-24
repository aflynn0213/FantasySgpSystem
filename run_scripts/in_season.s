#!/bin/bash

python update_scripts/get_projections_stats.py --mode eoy
python main.py -b _eoy -p _eoy -wk 26


