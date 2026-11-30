#!/usr/bin/env bash

set -o errexit

pip install -r requirements.txt

python manage.py collectstatic --no-input

python manage.py migrate

# Catch up any inactivity dates that elapsed since the previous deployment.
python manage.py process_employee_inactive
