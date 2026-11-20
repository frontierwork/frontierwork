#!/bin/bash
# FrontierWork stage verifier. Identical in every step except the stage name.
exec python3 /tests/grade.py --stage "__STAGE__"
