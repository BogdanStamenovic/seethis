#!/bin/bash
# Clean, uninterrupted run: the ground truth a resumed run is compared against.
/mnt/offload/cvoice-venv/bin/python "$(dirname "$0")/train.py" 1.0 "${1:-300}" | cut -d' ' -f1-3
