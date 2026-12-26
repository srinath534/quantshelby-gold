#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
g++ -O3 -std=c++20 -shared -fPIC quantshelby_core.cpp -o libquantshelby_core.so
echo "Compiled cpp_core/libquantshelby_core.so successfully."
