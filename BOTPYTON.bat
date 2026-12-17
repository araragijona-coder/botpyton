@echo off
setlocal
cd /d "%~dp0"
title BOTPYTON - Tu tecnico informatico
echo Iniciando BOTPYTON...
echo La aplicacion solo se ejecuta mientras esta ventana permanezca abierta.
echo No se inicia con Windows ni trabaja en segundo plano.
echo.
set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB="
echo Perfil de memoria de BOTPYTON:
echo   1. Adaptativo (recomendado; sin techo global adicional)
echo   2. Maximo 2 GB de memoria comprometida total para BOTPYTON
 echo   3. Maximo 4 GB de memoria comprometida total para BOTPYTON
choice /c 123 /n /m "Selecciona el perfil: "
if errorlevel 2 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=2048"
if errorlevel 3 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=4096"
echo.
python -m bot.simple_gui
if errorlevel 1 (
  echo.
  echo BOTPYTON no pudo abrir la interfaz. Comprueba Python 3.11+ y Tk/Tcl.
  echo Puedes utilizar BOTPYTON-CLI.bat como alternativa.
  pause
)
endlocal
