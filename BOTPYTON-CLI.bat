@echo off
setlocal
cd /d "%~dp0"
title BOTPYTON - trabajador local bajo demanda

set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB="
echo Perfil de memoria de BOTPYTON:
echo   1. Adaptativo (recomendado; sin techo global adicional)
echo   2. Maximo 2 GB de memoria comprometida total para BOTPYTON
 echo   3. Maximo 4 GB de memoria comprometida total para BOTPYTON
choice /c 123 /n /m "Selecciona el perfil: "
if errorlevel 2 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=2048"
if errorlevel 3 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=4096"
echo.
:menu
cls
echo ==================================================
echo  BOTPYTON - TRABAJADOR LOCAL
echo  Solo se ejecuta mientras esta ventana esta abierta.
echo  No instala servicios ni se agrega al inicio.
echo ==================================================
echo.
echo  1. Inspeccionar un proyecto (solo lectura)
echo  2. Ver perfil del sistema y presupuesto de memoria
echo  3. Detectar herramientas instaladas
echo  4. Consultar version de una herramienta registrada
echo  5. Validar plan de cambios locales (sin escribir)
echo  6. Aplicar plan local (escritura explicita + backups)
echo  7. Comprobar el nucleo
echo  8. Ejecutar las pruebas del propio BOTPYTON
echo  9. Agregar tarea JSON a la cola
echo  A. Ejecutar una tarea pendiente en un proyecto elegido
echo  B. Ver cola de tareas
echo  C. Detectar pruebas/builds del proyecto (sin ejecutarlos)
echo  D. Ejecutar una prueba/build detectado (requiere aprobacion)
echo  E. Crear workspace Git aislado (requiere repositorio limpio)
echo  F. Inspeccionar estado/diff de un workspace
echo  G. Salir
echo  H. Auditoria del PC (solo lectura, sin borrar ni actualizar nada)
echo  I. Ver procesos que mas memoria usan (solo lectura)
echo  J. Vista previa de limpieza (no borra nada)
echo  K. Inventario de aplicaciones instaladas (solo lectura)
echo  L. Limpiar archivos temporales mediante cuarentena reversible
echo  M. Restaurar una cuarentena usando su manifest.json
echo  N. Comprobar actualizaciones de aplicaciones (optativo; sin instalar)
echo  O. Ver auditoria local de PC Care (solo lectura)
echo  P. Vista previa de restauracion (integridad; no restaura)
echo  Q. Medir recursos con un diagnostico de una pasada (solo lectura)
echo  R. Analizar una carpeta para localizar archivos grandes (solo lectura)
echo  S. Buscar archivos duplicados por SHA-256 (solo lectura; no borra)
echo  T. Inventario de controladores locales (solo lectura; no actualiza)
echo  U. Estado reportado de discos (solo lectura; no repara)
echo  V. Diagnostico previo: requisitos, memoria y siguientes pasos (solo lectura)
echo  W. Analizar destinos de programas de inicio (solo lectura; no desactiva nada)
echo  X. Vista previa de cachés de navegadores (solo lectura; no borra nada)
echo  Y. Cuarentena reversible de caché seleccionada (confirmación escrita)
echo  Z. Restaurar caché desde manifest.json (verifica y no sobrescribe)
echo.
choice /c 123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ /n /m "Selecciona una opcion: "
if errorlevel 35 goto appcacherestore
if errorlevel 34 goto appcachequarantine
if errorlevel 33 goto appcachepreview
if errorlevel 32 goto startupadvisor
if errorlevel 31 goto doctor
if errorlevel 30 goto diskhealth
if errorlevel 29 goto driverinventory
if errorlevel 28 goto duplicateanalysis
if errorlevel 27 goto storageanalysis
if errorlevel 26 goto resourcebenchmark
if errorlevel 25 goto restorepreview
if errorlevel 24 goto auditcheck
if errorlevel 23 goto updatecheck
if errorlevel 22 goto restorecleanup
if errorlevel 21 goto quarantinecleanup
if errorlevel 20 goto appinventory
if errorlevel 19 goto cleanpreview
if errorlevel 18 goto processcheck
if errorlevel 17 goto pccheck
if errorlevel 16 goto end
if errorlevel 15 goto workspacestatus
if errorlevel 14 goto createworkspace
if errorlevel 13 goto runcheck
if errorlevel 12 goto listchecks
if errorlevel 11 goto queue
if errorlevel 10 goto workonce
if errorlevel 9 goto enqueue
if errorlevel 8 goto tests
if errorlevel 7 goto check
if errorlevel 6 goto applyplan
if errorlevel 5 goto dryplan
if errorlevel 4 goto probe
if errorlevel 3 goto tools
if errorlevel 2 goto systemprofile
if errorlevel 1 goto inspect

:inspect
echo.
set "PROJECT_PATH="
set /p "PROJECT_PATH=Ruta completa del proyecto a inspeccionar: "
if not defined PROJECT_PATH goto menu
python -m bot.main --inspect-repository "%PROJECT_PATH%"
if errorlevel 1 echo La inspeccion termino con un error.
echo.
pause
goto menu

:systemprofile
python -m bot.main --system-profile
echo.
pause
goto menu

:tools
python -m bot.main --tools
echo.
pause
goto menu

:probe
echo.
set "TOOL_ID="
set /p "TOOL_ID=ID registrado (por ejemplo git, python, node): "
if not defined TOOL_ID goto menu
python -m bot.main --probe-tool "%TOOL_ID%"
echo.
pause
goto menu

:dryplan
call :getplan
if not defined PLAN_PATH goto menu
if not defined PROJECT_PATH goto menu
python -m bot.main --local-plan "%PLAN_PATH%" --project-root "%PROJECT_PATH%"
echo.
pause
goto menu

:applyplan
echo ATENCION: esta opcion escribe archivos en el proyecto.
set "CONFIRM_WRITE="
set /p "CONFIRM_WRITE=Escribe APLICAR para continuar: "
if /i not "%CONFIRM_WRITE%"=="APLICAR" goto menu
call :getplan
if not defined PLAN_PATH goto menu
if not defined PROJECT_PATH goto menu
python -m bot.main --local-plan "%PLAN_PATH%" --project-root "%PROJECT_PATH%" --execute-local-plan
echo.
pause
goto menu

:getplan
set "PLAN_PATH="
set "PROJECT_PATH="
echo.
set /p "PLAN_PATH=Ruta completa del archivo JSON del plan: "
set /p "PROJECT_PATH=Ruta completa de la carpeta del proyecto: "
exit /b 0

:enqueue
echo.
set "TASK_PATH="
set /p "TASK_PATH=Ruta completa del archivo JSON de la tarea: "
if not defined TASK_PATH goto menu
python -m bot.main --enqueue "%TASK_PATH%"
echo.
pause
goto menu

:workonce
echo.
set "PROJECT_PATH="
set /p "PROJECT_PATH=Ruta del proyecto donde se ejecutara la tarea (usa . para BOTPYTON): "
if not defined PROJECT_PATH set "PROJECT_PATH=."
python -m bot.main --work-once --project-root "%PROJECT_PATH%"
echo.
pause
goto menu

:queue
python -m bot.main --queue
echo.
pause
goto menu

:listchecks
echo.
set "PROJECT_PATH="
set /p "PROJECT_PATH=Ruta completa del proyecto a analizar: "
if not defined PROJECT_PATH goto menu
python -m bot.main --list-project-checks --project-root "%PROJECT_PATH%"
echo.
pause
goto menu

:runcheck
echo.
set "PROJECT_PATH="
set /p "PROJECT_PATH=Ruta completa del proyecto: "
if not defined PROJECT_PATH goto menu
set "CHECK_ID="
set /p "CHECK_ID=ID exacto detectado (por ejemplo python-unittest o npm-test): "
if not defined CHECK_ID goto menu
echo ATENCION: el test/build puede ejecutar codigo del proyecto.
set "CONFIRM_CODE="
set /p "CONFIRM_CODE=Escribe EJECUTAR para autorizar: "
if /i not "%CONFIRM_CODE%"=="EJECUTAR" goto menu
python -m bot.main --run-project-check "%CHECK_ID%" --project-root "%PROJECT_PATH%" --execute-project-code
echo.
pause
goto menu

:createworkspace
echo.
set "PROJECT_PATH="
set /p "PROJECT_PATH=Ruta completa del repositorio Git limpio: "
if not defined PROJECT_PATH goto menu
set "TASK_ID="
set /p "TASK_ID=ID de la tarea para la rama aislada: "
if not defined TASK_ID goto menu
set "WORKSPACE_PARENT="
set /p "WORKSPACE_PARENT=Carpeta para workspaces (Enter = predeterminada): "
if defined WORKSPACE_PARENT (
  python -m bot.main --create-workspace "%TASK_ID%" --project-root "%PROJECT_PATH%" --workspace-parent "%WORKSPACE_PARENT%"
) else (
  python -m bot.main --create-workspace "%TASK_ID%" --project-root "%PROJECT_PATH%"
)
echo.
pause
goto menu

:workspacestatus
echo.
set "WORKSPACE_PATH="
set /p "WORKSPACE_PATH=Ruta completa del workspace Git: "
if not defined WORKSPACE_PATH goto menu
python -m bot.main --workspace-status "%WORKSPACE_PATH%"
echo.
pause
goto menu

:check
python -m bot.main --check
echo.
pause
goto menu

:tests
python -m unittest discover -s tests -v
echo.
pause
goto menu


:appinventory
echo.
echo Inventario de nombres, editor y version; no ejecuta desinstaladores.
python -m bot.main --pc-apps
echo.
pause
goto menu

:cleanpreview
echo.
echo VISTA PREVIA: solo enumera archivos temporales antiguos; no borra ni mueve archivos.
python -m bot.main --pc-cleanup-preview
echo.
pause
goto menu

:processcheck
echo.
echo Instantanea de memoria por proceso; no cierra ni cambia procesos.
python -m bot.main --pc-processes
echo.
pause
goto menu

:pccheck
echo.
echo AUDITORIA LOCAL: no borra archivos, no desactiva programas ni instala controladores.
python -m bot.main --pc-check
echo.
pause
goto menu

:end
endlocal
exit /b 0


:quarantinecleanup
echo.
echo ATENCION: se moveran archivos temporales antiguos a cuarentena, no se borraran permanentemente.
echo La herramienta mostrara y volvera a validar cada ruta antes de moverla.
python -m bot.main --pc-cleanup-quarantine
echo.
pause
goto menu

:restorecleanup
echo.
set "MANIFEST_PATH="
set /p "MANIFEST_PATH=Ruta completa del manifest.json de una cuarentena BOTPYTON: "
if not defined MANIFEST_PATH goto menu
python -m bot.main --pc-cleanup-restore "%MANIFEST_PATH%"
echo.
pause
goto menu


:updatecheck
echo.
echo Comprobacion optativa de actualizaciones con WinGet.
echo Puede usar red; solo enumera paquetes y NO instala ni actualiza nada.
python -m bot.main --pc-update-check
echo.
pause
goto menu


:restorepreview
echo.
set "MANIFEST_PATH="
set /p "MANIFEST_PATH=Ruta completa del manifest.json de la cuarentena: "
if not defined MANIFEST_PATH goto menu
python -m bot.main --pc-cleanup-restore-preview "%MANIFEST_PATH%"
echo.
pause
goto menu

:auditcheck
echo.
echo Registro local limitado; no publica rutas de archivos exactas.
python -m bot.main --pc-audit
echo.
pause
goto menu


:resourcebenchmark
echo.
echo Medicion puntual; puede tardar unos segundos y usa lectura local acotada.
echo No limpia, actualiza ni contacta servicios de red.
python -m bot.main --pc-benchmark
echo.
pause
goto menu


:storageanalysis
echo.
echo Analisis de almacenamiento de una carpeta elegida por ti.
echo Solo lee metadatos, limita tiempo/entradas y NO abre contenidos ni borra archivos.
set "STORAGE_PATH="
set /p "STORAGE_PATH=Ruta completa de la carpeta a analizar: "
if not defined STORAGE_PATH goto menu
python -m bot.main --pc-storage "%STORAGE_PATH%"
echo.
pause
goto menu


:duplicateanalysis
echo.
echo Busca duplicados exactos por hash dentro de una carpeta elegida.
echo Lee archivos en bloques para calcular SHA-256; no los sube ni los borra.
echo Limites por defecto: 5000 entradas, 5 segundos, maximo 32 MiB por archivo.
set "DUPLICATE_PATH="
set /p "DUPLICATE_PATH=Ruta completa de la carpeta a analizar: "
if not defined DUPLICATE_PATH goto menu
python -m bot.main --pc-duplicates "%DUPLICATE_PATH%"
echo.
pause
goto menu


:driverinventory
echo.
echo Inventario local de controladores Plug-and-Play.
echo No consulta Internet, no declara controladores obsoletos y no instala ni actualiza nada.
python -m bot.main --pc-drivers
echo.
pause
goto menu


:diskhealth
echo.
echo Instantanea local de estado de discos; no es un diagnostico S.M.A.R.T. completo.
echo No repara, formatea, optimiza ni modifica discos.
python -m bot.main --pc-disk-health
echo.
pause
goto menu


:doctor
echo.
echo Diagnostico de solo lectura: no ejecuta reparaciones ni instala nada.
python -m bot.main --doctor
echo.
pause
goto menu


:startupadvisor
echo.
echo Analisis local de destinos de inicio; no desactiva programas ni ejecuta comandos.
echo No mide el impacto real en el arranque y no recomienda desactivar por nombre solamente.
python -m bot.main --pc-startup-advisor
echo.
pause
goto menu

:appcachepreview
python -m bot.main --pc-app-cleanup-preview
echo.
pause
goto menu

:appcachequarantine
python -m bot.main --pc-app-cache-quarantine
echo.
pause
goto menu

:appcacherestore
echo.
set "CACHE_MANIFEST="
set /p "CACHE_MANIFEST=Ruta absoluta del manifest.json de la cuarentena: "
if not defined CACHE_MANIFEST goto menu
python -m bot.main --pc-app-cache-restore "%CACHE_MANIFEST%"
echo.
pause
goto menu
