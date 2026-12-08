@echo off
chcp 65001 >nul
rem v20.3: Python luon in/ghi UTF-8 (tieng Viet khong vo chu khi chuyen huong / ghi log)
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist .venv (
  echo [*] Tao moi truong Python lan dau...
  python -m venv .venv || (echo Can cai Python 3.10+ tu python.org & pause & exit /b 1)
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
if not exist .env if exist .env.example copy .env.example .env >nul
rem Co tham so (vi du: run.bat --wallet DIA_CHI, run.bat --merge-only) -> bo qua menu, chay nhu truoc
rem v20.9: --pack-results chay rieng (khong --resume/--open, khong pause) - dung duoc trong tac vu tu dong
if /i "%~1"=="--pack-results" goto pack
if "%~1"=="" goto menu
.venv\Scripts\python trace.py --resume %* --open
goto end

:menu
echo.
echo ==============================================
echo   DEV-TRACER - ban do dong tien vi dev Solana
echo ==============================================
echo   1. Chay tat ca: quet ban do (tiep tuc hang doi con do), kiem tra canh bao, cap nhat tong_hop.html
echo   2. Chi kiem tra canh bao dev ra coin moi (nhanh, chi tai giao dich moi)
echo   3. Quet holder token: nhap CA, xem vi dev/hop/cum dang gom hay xa (chi la du lieu)
echo   4. Mo trang chu (output\index.html: ban do tung dev, tong hop, quet holder)
echo   5. Chay tat ca: 1 (ban do) -^> 3 (tung CA) -^> 2 (canh bao) -^> mo trang chu (buoc loi van chay tiep)
echo   6. Ho so dev + So sanh nhieu dong (vi chung giua cac token da quet holder, khong ton credit)
echo   0. Thoat
echo.
set "CHON="
set /p "CHON=Chon 1, 2, 3, 4, 5, 6 hoac 0 roi bam Enter: "
if "%CHON%"=="1" goto all
if "%CHON%"=="2" goto alerts
if "%CHON%"=="3" goto holders
if "%CHON%"=="4" goto home
if "%CHON%"=="5" goto everything
if "%CHON%"=="6" goto compare
if "%CHON%"=="0" goto :eof
echo Lua chon khong hop le: "%CHON%"
goto menu

:all
echo [1] Dang chay tat ca...
.venv\Scripts\python trace.py --resume --total-budget 75 --alerts --menu-choice 1 --open
goto end

:alerts
echo [2] Dang kiem tra canh bao...
.venv\Scripts\python trace.py --merge-only --alerts --menu-choice 2 --open
goto end

:home
.venv\Scripts\python trace.py --index
if exist "output\index.html" start "" "output\index.html"
goto menu

:holders
set "CA="
set /p "CA=Dan dia chi token (CA) roi bam Enter: "
if not defined CA goto menu
set "CA=%CA:"=%"
set "CA=%CA: =%"
if not defined CA goto menu
set "GIO="
set /p "GIO=So gio xet gom/xa (Enter = 72): "
if "%GIO%"=="" set "GIO=72"
echo [3] Dang quet holder "%CA%" ...
.venv\Scripts\python trace.py --holders "%CA%" --hours "%GIO%" --menu-choice 3 --open
echo.
echo Xong. Ket qua: output\holders\, output\run_log.csv
pause
goto :eof

:everything
set "CAS="
set /p "CAS=Dan CA token cho lua chon 3 (nhieu CA cach nhau dau cach/dau phay, Enter = bo qua): "
if defined CAS set "CAS=%CAS:"=%"
set "GIO="
set /p "GIO=So gio xet gom/xa (Enter = 72): "
if "%GIO%"=="" set "GIO=72"
if defined CAS (
  .venv\Scripts\python trace.py --all --holders "%CAS%" --hours "%GIO%" --open
) else (
  .venv\Scripts\python trace.py --all --hours "%GIO%" --open
)
echo.
echo Xong. Xem tom tat o tren, output\index.html, output\run_log.csv
pause
goto :eof

:compare
set "CAS="
set /p "CAS=Dan cac CA muon so sanh (cach nhau dau cach/dau phay, Enter = tat ca token da quet): "
if defined CAS set "CAS=%CAS:"=%"
.venv\Scripts\python trace.py --compare "%CAS%" --open
goto menu

:end
echo.
echo Xong. Ket qua: output\tong_hop.html, output\alerts.csv, output\run_log.csv
pause
goto :eof

:pack
rem v20.9: nen ket qua an toan (khong .env, khong *.db, khong ma nguon) - khong pause, tra ma thoat
.venv\Scripts\python trace.py %*
exit /b %errorlevel%
