#!/bin/sh
set -eu
python3 -B -c 'from eval_agentplat.markers import step_or_handle_marker; from pyregister import Registrable'
