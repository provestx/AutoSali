#!/bin/bash
set -euo pipefail
umask 077
cd -P "$(/usr/bin/dirname "$0")"
exec /bin/bash scripts/mac.sh history
