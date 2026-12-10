# Plataforma IoT de supervisión de redes de incendio (CIMUBB)

Nodos ESP32/ESP8266 con sensores publican sus lecturas por MQTT. Un backend en Python las valida, detecta alertas por umbral, analiza tendencias y anomalías, y las difunde por WebSocket a un dashboard web con mapa del recinto. Las inspecciones físicas de extintores, red húmeda y detectores se registran desde el celular con códigos QR. Todo se guarda en PostgreSQL.

Repositorio: https://github.com/RezeLover/TesisMatiasPacheco-MonitoreoRedesDeIncendios.git

## Requisitos

Docker Desktop (Windows o macOS) o Docker Engine con Compose (Linux).

## Puesta en marcha

1. Clonar el repositorio y entrar a la carpeta.
2. Crear el archivo de configuración: `Copy-Item .env.example .env` (PowerShell) o `cp .env.example .env`.
3. Editar `.env` y reemplazar cada valor `cambiar_por_...`. Sin `DB_PASSWORD` y las credenciales MQTT los contenedores no arrancan.
4. `docker compose up -d --build`
5. Abrir http://localhost:8080 e ingresar con el usuario `admin` y la clave definida en `ADMIN_PASSWORD`. Desde el menú de la llama → **Gestionar usuarios** se crean las cuentas de cada persona.

## Usuarios y roles

Cada persona entra con su propio usuario y clave. Las claves se guardan como hash PBKDF2-SHA256 con sal (nunca en texto plano).

| Rol | Qué puede hacer |
|---|---|
| Administrador | Todo: gestionar usuarios y nodos, editar el mapa, imprimir QR, probar la alarma, reconocer alarmas e inspeccionar |
| Operador | Ver panel, mapa y predictivo, reconocer alarmas y registrar inspecciones por QR |

Los usuarios no se borran, se desactivan, para conservar quién reconoció cada alerta y quién hizo cada inspección. Siempre queda al menos un administrador activo.

Al presionar el ícono de la llama (arriba a la izquierda) se abre el menú de usuario: **Mi perfil** (datos de la cuenta y cambio de la propia clave), **Gestionar usuarios** (solo administrador), **Modo claro / Modo oscuro** y **Cerrar sesión**. Al cambiar la clave se cierran las demás sesiones abiertas de esa persona. El modo claro es de alto contraste, pensado para pantallas con luz fuerte, y cada navegador recuerda el modo elegido.

## Variables de `.env`

| Variable | Para qué |
|---|---|
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Base de datos PostgreSQL (la crea el contenedor) |
| `MQTT_USER`, `MQTT_PASSWORD` | Credencial de los nodos (`config.h` del firmware). Cada nodo solo puede publicar en `cimubb/<su NODE_ID>/sensores` |
| `MQTT_BACKEND_USER`, `MQTT_BACKEND_PASSWORD` | Credencial del backend, con acceso a todos los canales |
| `ADMIN_PASSWORD` | Clave del usuario inicial `admin`. Solo se usa la primera vez, cuando todavía no hay usuarios |
| `RETENCION_DIAS` | Días que se conservan las mediciones detalladas (por defecto 90) |
| `SENSOR_SIN_LECTURA_S` | Opcional: segundos sin lectura de un sensor antes de alertar (por defecto 300) |
| `WS_PORT`, `DASHBOARD_PORT` | Puertos publicados del WebSocket (8766) y del dashboard (8080) |

## Servicios

- `mosquitto`: broker MQTT con usuario, clave y permisos por nodo (puerto 1883).
- `backend`: recibe las lecturas, detecta alertas, corre el análisis predictivo cada minuto (solo de los nodos registrados en Gestionar nodos), atiende el dashboard (WebSocket 8766) y los formularios de inspección.
- `postgres`: tablas `usuarios`, `nodos`, `mediciones`, `alertas`, `mapa_zonas`, `zona_nodos` (qué nodos tiene cada zona), `reemplazos_nodo` y `revisiones`, unidas con claves foráneas. No expone puerto.
- `dashboard`: Nginx publicando la carpeta `Web/` tal cual (no necesita imagen propia) y reenviando `/ws/` al WebSocket del backend, de modo que el navegador y el celular solo necesitan el puerto del dashboard.

El botón **Probar alarma** (solo administrador) hace sonar la alarma unos segundos en todas las pantallas sin registrar una alerta.

Los paneles laterales del Panel y la lista de nodos del Predictivo se esconden con el botón de flecha de su borde; cada navegador recuerda cómo quedaron. Si aparece una alarma crítica nueva, el panel izquierdo se vuelve a abrir para mostrar **Reconocer alarma**. En los gráficos del Predictivo los períodos largos sin lecturas se muestran como una franja angosta ("N días sin datos"), para que los datos existentes ocupen el ancho del gráfico.

## Carpetas

| Carpeta | Contenido |
|---|---|
| `Backend/` | `backend_server.py` (MQTT, WebSocket, alertas, usuarios y sesiones, QR), `db.py` (PostgreSQL), `claves.py` (hash de claves), `analisis.py` (tendencias y anomalías) |
| `Web/` | Todo lo que publica Nginx: `index.html` (la página del panel) y una carpeta por pestaña: `monitoreo/` (con `usuarios.js`: menú de usuario, perfil y gestión de usuarios, y `sweetalert2.all.min.js`: ventanas de confirmación), `mapa/` (con el plano, los íconos y `qrcode.js`), `predictivo/`, y `inspeccion/` (la página que abre el QR en el celular) |
| `docker/` | `Dockerfile` del backend y configuración de Mosquitto y Nginx |

Fuera de este repositorio: el firmware de los nodos y la guía de instalación del servidor, en `Firmware-y-Despliegue/`.

## Nodos físicos

Cada nodo necesita un `config.h` (copiar `Firmware/config.h.example`) con la red WiFi, la IP del servidor y el `MQTT_USER`/`MQTT_PASSWORD` del `.env`. El `NODE_ID` de cada nodo debe ser único, porque el broker lo usa para limitar en qué canal puede publicar.

Cuando llega un `NODE_ID` desconocido, el nodo aparece en **Gestionar nodos → Nodos nuevos detectados** y sus lecturas se guardan, pero no se muestra en el Panel hasta que un administrador elija:

- **Agregar como nuevo**: queda registrado como un nodo más.
- **Reemplaza a…**: toma el lugar de un nodo existente (por ejemplo, una placa que se cambió o se reprogramó con otro ID). Hereda su zona, sensores, ubicación en el mapa y todo su historial, y queda anotado quién hizo el cambio y cuándo.

Un nodo preparado antes con **+ Preparar nodo nuevo** se acepta solo al publicar. Desde Mapa → MODO EDICIÓN se ubican en el plano; un nodo puede estar en varias zonas. Al eliminar un nodo queda dado de baja: deja de aparecer en el Panel y en el Predictivo, pero su historial se conserva (la base de datos no permite borrar un nodo con mediciones).

## Reglas de la base de datos

| Relación | Al cambiar el ID | Al borrar |
|---|---|---|
| `mediciones`, `alertas` → `nodos` | Se actualiza sola (CASCADE) | No se permite si hay historial (RESTRICT); el nodo se da de baja |
| `zona_nodos` → `nodos` y `mapa_zonas` | Se actualiza sola (CASCADE) | Se borra el vínculo (CASCADE) |
| `revisiones` → `mapa_zonas` | Se actualiza sola (CASCADE) | La revisión se conserva con el nombre de la zona (SET NULL) |
| `alertas`, `revisiones`, `reemplazos_nodo` → `usuarios` | Se actualiza sola (CASCADE) | No se permite (RESTRICT); el usuario se desactiva |
