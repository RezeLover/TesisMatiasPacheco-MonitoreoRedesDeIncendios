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
5. Abrir http://localhost:8080 e ingresar con `ADMIN_PASSWORD` (puede hacer todo) o `VISOR_PASSWORD` (solo mira).

## Variables de `.env`

| Variable | Para qué |
|---|---|
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Base de datos PostgreSQL (la crea el contenedor) |
| `MQTT_USER`, `MQTT_PASSWORD` | Credencial de los nodos (`config.h` del firmware). Cada nodo solo puede publicar en `cimubb/<su NODE_ID>/sensores` |
| `MQTT_BACKEND_USER`, `MQTT_BACKEND_PASSWORD` | Credencial del backend, con acceso a todos los canales |
| `ADMIN_PASSWORD`, `VISOR_PASSWORD` | Claves de acceso al dashboard, por rol |
| `INSPECCION_PIN` | PIN que piden los formularios de inspección por QR |
| `RETENCION_DIAS` | Días que se conservan las mediciones detalladas (por defecto 90) |
| `SENSOR_SIN_LECTURA_S` | Opcional: segundos sin lectura de un sensor antes de alertar (por defecto 300) |
| `WS_PORT`, `DASHBOARD_PORT` | Puertos publicados del WebSocket (8766) y del dashboard (8080) |

## Servicios

- `mosquitto`: broker MQTT con usuario, clave y permisos por nodo (puerto 1883).
- `backend`: recibe las lecturas, detecta alertas, corre el análisis predictivo cada 15 minutos, atiende el dashboard (WebSocket 8766) y los formularios de inspección.
- `postgres`: tablas `nodos`, `mediciones`, `alertas`, `mapa_zonas` y `revisiones`. No expone puerto.
- `dashboard`: Nginx publicando la carpeta `Web/` tal cual (no necesita imagen propia) y reenviando `/ws/` al WebSocket del backend, de modo que el navegador y el celular solo necesitan el puerto del dashboard.

El botón PROBAR ALARMA (solo administrador) hace sonar la alarma unos segundos en todas las pantallas sin registrar una alerta.

## Carpetas

| Carpeta | Contenido |
|---|---|
| `Backend/` | `backend_server.py` (MQTT, WebSocket, alertas, sesiones, QR), `db.py` (PostgreSQL), `analisis.py` (tendencias y anomalías) |
| `Web/` | Todo lo que publica Nginx: `index.html` (la página del panel) y una carpeta por pestaña: `monitoreo/`, `mapa/` (con el plano, los íconos y `qrcode.js`), `predictivo/`, y `inspeccion/` (la página que abre el QR en el celular) |
| `docker/` | `Dockerfile` del backend y configuración de Mosquitto y Nginx |

Fuera de este repositorio: el firmware de los nodos y la guía de instalación del servidor, en `Firmware-y-Despliegue/`.

## Nodos físicos

Cada nodo necesita un `config.h` (copiar `Firmware/config.h.example`) con la red WiFi, la IP del servidor y el `MQTT_USER`/`MQTT_PASSWORD` del `.env`. El `NODE_ID` de cada nodo debe ser único, porque el broker lo usa para limitar en qué canal puede publicar. Los nodos se registran solos la primera vez que publican; desde GESTIONAR NODOS se les asigna zona y sensores, y desde MAPA → MODO EDICIÓN se ubican en el plano.
