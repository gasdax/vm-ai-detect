#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
export PYTHONUTF8=1

if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 Python 3.8 或更高版本。"
  exit 1
fi

if [ ! -d .venv ]; then
  echo "首次运行，正在创建虚拟环境……"
  python3 -m venv .venv
fi

. .venv/bin/activate
if ! python -c "import flask, paramiko, openpyxl, cryptography, requests" >/dev/null 2>&1; then
  echo "正在安装依赖，第一次可能需要几分钟……"
  pip install -r requirements.txt
fi

python app.py
