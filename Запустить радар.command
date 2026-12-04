#!/bin/sh
cd "$(dirname "$0")"
python3 -c "import openpyxl" 2>/dev/null || python3 -m pip install --user openpyxl
python3 -m molradar.app
