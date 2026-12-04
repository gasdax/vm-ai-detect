@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1

where python >nul 2>&1
if errorlevel 1 (
  echo 未找到 Python，请先安装 Python 3.8 或更高版本，安装时勾选 Add Python to PATH。
  pause
  exit /b 1
)

if not exist .venv (
  echo 首次运行，正在创建虚拟环境……
  python -m venv .venv
)

call .venv\Scripts\activate.bat
python -c "import flask, paramiko, openpyxl, cryptography, requests" >nul 2>&1
if errorlevel 1 (
  echo 正在安装依赖，第一次可能需要几分钟……
  pip install -r requirements.txt
)

python app.py
pause
