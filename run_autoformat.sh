#!/bin/bash
set -e
python -m black . --exclude 'third-party|\.venv|outputs|multirun|Results|ref/|property_verification_step3'
docformatter -i -r . --exclude venv .venv third-party outputs multirun Results ref experiments/property_verification_step3
isort . --skip .venv --skip third-party --skip outputs --skip multirun --skip Results --skip ref --skip experiments/property_verification_step3
