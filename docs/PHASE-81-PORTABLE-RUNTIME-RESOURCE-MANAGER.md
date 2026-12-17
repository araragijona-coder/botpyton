# Fase 81 — Runtime portable y gestor de recursos

**Base de trabajo:** 28df5d950b9d0786c2230e503e925abf6f00d78e  
**Rama:** bot-bootstrap/phase-81-portable-runtime-resource-manager

## Alcance de esta entrega (81.1)

Se incorpora un límite opcional de memoria comprometida para el proceso principal de BotPyton y todos los procesos descendientes, mediante un Windows Job Object. Los perfiles admitidos son exactamente 2.048 MB y 4.096 MB. El perfil automático sigue siendo el predeterminado y conserva el comportamiento previo.

Los lanzadores de Windows presentan tres elecciones al iniciar: automático, techo de 2 GB o techo de 4 GB. La selección se transmite al proceso mediante BOTPYTON_RESOURCE_MEMORY_LIMIT_MB. También se puede usar el CLI:

~~~powershell
python -m bot.main --resource-memory-limit-mb 2048 --system-profile
python -m bot.main --resource-memory-limit-mb 4096 --autonomous-cycle
~~~

### Reglas de seguridad

- El límite se aplica al proceso BotPyton actual y su árbol de descendientes, no solo a los procesos de herramientas.
- El mecanismo limita memoria comprometida total del Job Object. No es una reserva de RAM física ni equivale exactamente al conjunto de trabajo mostrado por el Administrador de tareas.
- Se exige al iniciar al menos 1.024 MB de memoria física disponible adicionales al techo solicitado. Por eso el perfil 2 GB requiere como mínimo 3.072 MB disponibles y el de 4 GB requiere 5.120 MB.
- Si la medición de memoria no está disponible, la plataforma no es Windows, el Job Object no se puede crear o Windows rechaza la asignación (por ejemplo, por restricciones de un Job Object padre), el inicio solicitado se bloquea. No se continúa fingiendo que el límite está activo.
- El perfil de 4 GB requiere Python y Windows de 64 bits; en un runtime de 32 bits se bloquea con un mensaje explícito en vez de provocar un desbordamiento.
- El identificador del Job Object permanece abierto durante la vida de BotPyton. Al cerrar el proceso, KILL_ON_JOB_CLOSE termina descendientes que sigan activos.
- La selección no se puede cambiar dentro de una instancia activa; hay que cerrar y volver a iniciar BotPyton.
- Si BotPyton o una herramienta supera el techo y necesita reservar más memoria comprometida, una asignación puede fallar y la tarea puede terminar con error. El límite no cierra programas ajenos ni promete evitar toda paginación si la memoria física disponible cae durante el trabajo.
- El techo no controla CPU, GPU, ancho de banda ni acceso a la red. Las operaciones locales siguen sin red; las operaciones GitHub/WinGet y el código de proyectos conservan sus permisos y límites separados.
- El perfil automático no impone el nuevo techo global y mantiene los topes existentes del ejecutor para procesos de herramientas.

## Estado del formato portable anterior

El paquete actual BOTPYTON-portable.zip sigue siendo un archivo de código fuente: requiere Python 3.11+ instalado, no incluye intérprete, no es un EXE autónomo y no contiene estado de usuario, credenciales ni proyectos externos. Esta entrega no cambia ni exagera esa garantía.

## Diseño objetivo de distribución portable

La siguiente distribución debe separar instalación y datos para permitir actualizar/reemplazar el programa sin perder el estado del usuario:

~~~text
BOTPYTON-PORTABLE/
  BotPyton.exe
  runtime/
  app/
  data/
    config/
    memory/
    queue/
    reports/
    audits/
    backups/
  logs/
  projects/
~~~

El runtime debe empaquetarse desde una distribución CPython de Windows verificada, con hashes y pruebas de Tk/Tcl, módulos estándar, DLL y arquitectura. No se debe descargar ni ejecutar un intérprete desconocido en el equipo de destino. Se prefiere distribución de carpeta sobre EXE único para evitar extracción temporal y sobrecarga innecesaria.

Los datos portables deben usar rutas relativas al directorio de datos, migraciones versionadas, escritura atómica, restauración y comprobación de integridad. Las credenciales no deben copiarse en texto plano: cada equipo debe autenticarse de nuevo o usar un almacén seguro del sistema (por ejemplo, Windows Credential Manager). Los proyectos externos solo deben incluirse por selección explícita.

## Hitos pendientes

- **81.2 — Datos portables:** mover memoria, cola, informes, auditorías, copias y configuración a un directorio de datos independiente, con migración compatible y rollback.
- **81.3 — Runtime autocontenido:** producir una distribución Windows de carpeta que funcione sin Python preinstalado; comprobar arranque, Tk/Tcl, arquitectura, antivirus/SmartScreen, tamaño y consumo real.
- **81.4 — Controles de recursos en interfaz:** mostrar perfil activo, RAM disponible y motivo de bloqueo; permitir modificar el perfil antes de reiniciar, nunca cambiarlo silenciosamente durante una tarea.
- **81.5 — Pruebas de rendimiento:** medir memoria privada/comprometida y CPU en reposo, diagnóstico PC, inspección de repositorio y pruebas de proyecto; no fijar objetivos de consumo sin medición repetible.

La red y el procesador pertenecen siempre al equipo anfitrión donde se ejecuta BotPyton. No se usa el hardware de otra computadora a distancia ni se crea un servicio de red local automáticamente.


## Fase 81.2 — Almacenamiento portable separado

Se añadió un resolvedor centralizado en \`bot/data_paths.py\`. El cambio conserva la distribución de rutas anterior en modo fuente y solo separa datos cuando se configura \`BOTPYTON_DATA_DIR\` o se ejecuta una aplicación congelada.

### Contrato de rutas

- \`BOTPYTON_DATA_DIR\` debe ser una ruta absoluta a la carpeta \`.cerebro\` de datos. Se rechazan rutas relativas, vacías, archivos donde se espera un directorio y componentes existentes que sean enlaces simbólicos o puntos de reanálisis de Windows.
- En una distribución congelada de carpeta \`BOTPYTON-PORTABLE/App/BotPyton.exe\`, la ruta se resuelve automáticamente como \`BOTPYTON-PORTABLE/Data/.cerebro\`. Una variable de entorno explícita tiene prioridad.
- En el modo fuente sin variable, se mantienen las rutas históricas del proyecto (\`.cerebro\`) y el directorio de copias de seguridad anterior. No se mueve ni se renombra el estado existente.
- Se encaminan al almacén portable: memoria/cola, informes de tareas, informes de ciclos, respaldos de reparaciones conocidas, respaldos transaccionales de cambios locales, cuarentena/auditoría de PC Care, cuarentena de caché del navegador y worktrees aislados.
- Los informes externos usan referencias lógicas \`@botpyton-data/reports/<sha16>.json\`. El recuperador de órdenes solo las acepta en modo portable, mantiene la comprobación de SHA/identidad y no amplía el patrón a rutas arbitrarias. Los informes históricos \`.cerebro/reports/<sha16>.json\` siguen siendo válidos.
- Los archivos de configuración y logs/auditorías de agentes locales indicados por una configuración explícita continúan respetando esa ruta explícita; no se copian de forma implícita.
- No se exportan credenciales ni secretos al disco portable.
- La configuración de la ruta de datos se resuelve antes de crear cola o informes; el perfil `--system-profile` informa modo y ubicación. El modo fuente no cambia de ruta automáticamente.
- La cuarentena del navegador sigue inspeccionando perfiles en `%LOCALAPPDATA%`, pero sus manifiestos y archivos apartados van al almacén portable cuando el modo portable está activo.

### Límite de la migración

La separación de rutas no copia automáticamente el antiguo \`.cerebro\` del repositorio al nuevo directorio \`Data/.cerebro\`. El original permanece intacto. Antes de distribuir un paquete portable a un equipo con estado previo, falta un importador explícito de datos con vista previa, inventario/hash, confirmación humana, publicación atómica y rollback. Hasta entonces, no se debe apuntar una instalación existente a una carpeta de datos vacía esperando que el sistema haya trasladado su memoria.

Para probar la separación en una sesión fuente:

~~~powershell
$env:BOTPYTON_DATA_DIR = "D:\BOTPYTON-PORTABLE\Data\.cerebro"
python -m bot.main --system-profile
~~~

El perfil informa la ruta real y el modo de almacenamiento. La variable no se añade a los lanzadores actuales para evitar cambiar de ubicación silenciosamente en una instalación existente.
