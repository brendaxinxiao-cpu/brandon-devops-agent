set -eu
python -m pip install -q -r requirements.txt
python -m pytest -q
