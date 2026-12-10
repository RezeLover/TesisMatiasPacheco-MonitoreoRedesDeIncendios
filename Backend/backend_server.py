import asyncio
import base64
import binascii
import json
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import paho.mqtt.client as mqtt
from websockets.exceptions import ConnectionClosed

try:
    from websockets.legacy.server import serve as _ws_serve
except ImportError:
    from websockets import serve as _ws_serve

import analisis
import claves
import db

MQTT_HOST      = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT      = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER      = os.getenv("MQTT_USER", "")
MQTT_PASSWORD  = os.getenv("MQTT_PASSWORD", "")
MQTT_TOPIC_SUB = "cimubb/+/sensores"

WS_HOST = os.getenv("WS_HOST", "0.0.0.0")
WS_PORT = 8766

BUFFER_SIZE = 200

NODO_TIMEOUT_S  = 60.0
WATCHDOG_TICK_S = 10.0

UMBRAL_TEMP    = analisis.LIMITES["temperatura"]
UMBRAL_HUM     = analisis.LIMITES["humedad"]
UMBRAL_PRESION = analisis.LIMITES["presion_bar"]
UMBRAL_HUMO    = analisis.LIMITES["humo_ppm"]

ANALISIS_CADA_S   = 60
EDAD_ATRASADA_S   = 10
CIERRE_ALERTA_S   = {"umbral": 30, "sistema": 0, "analisis": 1800}

REVISION_DIAS    = 30
FOTO_MAX_BYTES   = 500 * 1024
COMENTARIO_MAX   = 500

ADMIN_PASSWORD       = os.getenv("ADMIN_PASSWORD", "")
ROLES                = {"admin": "Administrador", "operador": "Operador"}
PATRON_USUARIO       = re.compile(r"^[a-z0-9._-]{3,32}$")
CLAVE_MIN            = 8
SESION_HORAS         = 12
LOGIN_MAX_FALLOS     = 5
SENSOR_SIN_LECTURA_S = int(os.getenv("SENSOR_SIN_LECTURA_S", "300"))
PRUEBA_ALARMA_S = 8
INTENTOS_MAX_IP      = 10
BLOQUEO_IP_S         = 300
RETENCION_DIAS       = int(os.getenv("RETENCION_DIAS", "90"))

COMANDOS_ADMIN = {"probar_alarma", "crear_nodo", "editar_nodo", "eliminar_nodo", "aceptar_nodo", "reemplazar_nodo",
                  "guardar_zona", "eliminar_zona", "listar_usuarios", "guardar_usuario", "cambiar_estado_usuario"}

CHECKLIST = {
    "extintor": [
        {"id": "ubicacion", "texto": "En su lugar y con acceso libre"},
        {"id": "manometro", "texto": "Manómetro en zona verde"},
        {"id": "sello",     "texto": "Sello y pasador intactos"},
        {"id": "estado",    "texto": "Sin daños ni corrosión"},
        {"id": "etiqueta",  "texto": "Etiqueta de mantención vigente"},
    ],
    "red_humeda": [
        {"id": "acceso",   "texto": "Gabinete con acceso libre"},
        {"id": "manguera", "texto": "Manguera enrollada y sin daños"},
        {"id": "piton",    "texto": "Pitón presente"},
        {"id": "valvula",  "texto": "Válvula sin fugas"},
        {"id": "puerta",   "texto": "Puerta o vidrio en buen estado"},
    ],
    "detector": [
        {"id": "estado", "texto": "Sin daños"},
        {"id": "libre",  "texto": "No está tapado ni obstruido"},
        {"id": "led",    "texto": "El LED parpadea"},
    ],
}

SENSORES_VALIDOS = ["temperatura", "humedad", "presion", "humo", "detector", "fuga", "gabinete",
                    "llama", "acceso", "extintor"]

CAMPO_POR_SENSOR = {
    "temperatura": "temperatura",
    "humedad":     "humedad",
    "presion":     "presion_bar",
    "humo":        "humo_ppm",
    "detector":    "detector_activo",
    "fuga":        "fuga_detectada",
    "gabinete":    "gabinete_abierto",
    "llama":       "llama_detectada",
    "acceso":      "acceso_obstruido",
    "extintor":    "extintor_presente",
}

CAMPOS_NUMERICOS  = ("temperatura", "humedad", "presion_bar", "humo_ppm", "edad_s", "distancia_cm")
CAMPOS_BOOLEANOS  = tuple(c for c in CAMPO_POR_SENSOR.values() if c not in CAMPOS_NUMERICOS)
CAMPOS_PERMITIDOS = {"node_id", "zona", "edad_s", "distancia_cm"} | set(CAMPO_POR_SENSOR.values())

REGLAS_ALERTA = [
    ("temperatura",       lambda v: float(v) > UMBRAL_TEMP,    "TEMP_ALTA",              "CRITICO",     "°C"),
    ("humedad",           lambda v: float(v) < UMBRAL_HUM,     "HUMEDAD_BAJA",           "CRITICO",     "%"),
    ("presion_bar",       lambda v: float(v) < UMBRAL_PRESION, "PRESION_BAJA",           "CRITICO",     "bar"),
    ("humo_ppm",          lambda v: int(v) > UMBRAL_HUMO,      "HUMO_ALTO",              "CRITICO",     "ppm"),
    ("detector_activo",   lambda v: not v,                     "DETECTOR_SIN_RESPUESTA", "ADVERTENCIA", ""),
    ("fuga_detectada",    bool,                                "FUGA_DETECTADA",         "CRITICO",     ""),
    ("gabinete_abierto",  bool,                                "GABINETE_ABIERTO",       "ADVERTENCIA", ""),
    ("llama_detectada",   bool,                                "LLAMA_DETECTADA",        "CRITICO",     ""),
    ("acceso_obstruido",  bool,                                "ACCESO_OBSTRUIDO",       "ADVERTENCIA", ""),
    ("extintor_presente", lambda v: not v,                     "EXTINTOR_RETIRADO",      "ADVERTENCIA", ""),
]

NIVEL_POR_CODIGO = {regla[2]: regla[3] for regla in REGLAS_ALERTA}

TIPOS_ZONA = ["red_humeda", "extintor", "detector"]
PISO_MAX   = 9

dashboards     = set()
buffer_datos   = deque(maxlen=BUFFER_SIZE)
pkt_counter    = 0
nodos_estado   = {}
nodos_registro = {}
nodos_pendientes = {}
mapa_zonas     = {}
mqtt_client    = None
_loop          = None

episodios        = {}
ultimo_analisis  = {}
fallos_login     = {}
sesiones         = {}
conexiones       = {}
ultima_lectura   = {}
alertas_sin_bd   = {}
_lock_episodios  = threading.Lock()
_ids_memoria     = 0


def ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sensores_de_paquete(raw: dict) -> list:
    return [s for s, campo in CAMPO_POR_SENSOR.items() if campo in raw]


def filtrar_por_sensores(raw: dict, sensores: list) -> dict:
    permitidos = {CAMPO_POR_SENSOR[s] for s in sensores if s in CAMPO_POR_SENSOR}
    campos_sensor = set(CAMPO_POR_SENSOR.values())
    return {k: v for k, v in raw.items() if k not in campos_sensor or k in permitidos}


def _estado_inicial(zona: str) -> dict:
    return {"online": False, "last_seen": None, "zona": zona}


def lista_nodos_registro() -> list:
    return [
        {"node_id": nid, "zona": info["zona"], "sensores": info["sensores"]}
        for nid, info in sorted(nodos_registro.items())
    ]


def lista_pendientes() -> list:
    return [{"node_id": nid, **info} for nid, info in sorted(nodos_pendientes.items())]


def nombre_zona(zona) -> str:
    return str(zona or "—").strip()[:64] or "—"


def registrar_nodo(node_id: str, zona, sensores: list):
    zona = nombre_zona(zona)
    nodos_pendientes.pop(node_id, None)
    nodos_registro[node_id] = {"zona": zona, "sensores": sensores}
    db.guardar_nodo(node_id, zona, sensores)
    nodos_estado.setdefault(node_id, _estado_inicial(zona))["zona"] = zona


def anotar_pendiente(node_id: str, zona, sensores: list) -> bool:
    info = nodos_pendientes.get(node_id)
    if info and all(s in info["sensores"] for s in sensores):
        info["visto"] = ahora_iso()
        return False
    conocidos = set(sensores) | set(info["sensores"] if info else [])
    sensores = [s for s in SENSORES_VALIDOS if s in conocidos]
    zona = info["zona"] if info else nombre_zona(zona)
    nodos_pendientes[node_id] = {"zona": zona, "sensores": sensores, "visto": ahora_iso()}
    db.guardar_nodo(node_id, zona, sensores, "pendiente")
    return True


def traspasar_nodo(anterior: str, nuevo: str):
    nodos_pendientes.pop(nuevo, None)
    nodos_registro[nuevo] = nodos_registro.pop(anterior)
    nodos_estado.pop(anterior, None)
    nodos_estado[nuevo] = _estado_inicial(nodos_registro[nuevo]["zona"])
    ultimo_analisis.pop(anterior, None)
    with _lock_episodios:
        for clave in [k for k in episodios if k[0] == anterior]:
            episodios.setdefault((nuevo, clave[1]), []).extend(episodios.pop(clave))
        for clave in [k for k in ultima_lectura if k[0] == anterior]:
            ultima_lectura[(nuevo, clave[1])] = ultima_lectura.pop(clave)
    for alerta in alertas_sin_bd.values():
        if alerta["datos"].get("node_id") == anterior:
            alerta["datos"]["node_id"] = nuevo
    for paquete in buffer_datos:
        if paquete.get("node_id") == anterior:
            paquete["node_id"] = nuevo
    for zona in mapa_zonas.values():
        zona["node_ids"] = [nuevo if n == anterior else n for n in zona["node_ids"]]


def cargar_nodos_registro():
    for n in db.obtener_nodos():
        if n["estado"] == "pendiente":
            nodos_pendientes[n["node_id"]] = {"zona": n["zona"], "sensores": n["sensores"], "visto": n["visto"]}
            continue
        nodos_registro[n["node_id"]] = {"zona": n["zona"], "sensores": n["sensores"]}
        nodos_estado.setdefault(n["node_id"], _estado_inicial(n["zona"]))
    if nodos_registro:
        print(f"[NODOS] {len(nodos_registro)} nodo(s) cargados del registro")
    if nodos_pendientes:
        print(f"[NODOS] {len(nodos_pendientes)} nodo(s) nuevos esperando aprobación: {', '.join(nodos_pendientes)}")


def _fraccion(valor, minimo: float = 0.0) -> float:
    try:
        return min(1.0, max(minimo, float(valor)))
    except (TypeError, ValueError):
        return minimo


def _piso(valor) -> int:
    try:
        return min(PISO_MAX, max(1, int(valor)))
    except (TypeError, ValueError):
        return 1


def sanear_zona(z):
    if not isinstance(z, dict):
        return None
    zid = str(z.get("id") or "").strip()[:32]
    if not zid:
        return None
    node_ids = z.get("node_ids") if isinstance(z.get("node_ids"), list) else []
    return {
        "id":       zid,
        "nombre":   (str(z.get("nombre") or "").strip() or "Zona sin nombre")[:64],
        "tipo":     z.get("tipo") if z.get("tipo") in TIPOS_ZONA else TIPOS_ZONA[0],
        "x":        _fraccion(z.get("x")),
        "y":        _fraccion(z.get("y")),
        "w":        _fraccion(z.get("w"), 0.005),
        "h":        _fraccion(z.get("h"), 0.005),
        "piso":     _piso(z.get("piso")),
        "node_ids": [str(n)[:64] for n in node_ids if n],
    }


def cargar_zonas():
    for z in db.obtener_zonas():
        mapa_zonas[z["id"]] = z
    if mapa_zonas:
        print(f"[MAPA] {len(mapa_zonas)} zona(s) cargadas del registro")


def quitar_nodo_de_zonas(node_id: str) -> bool:
    cambio = False
    for zona in mapa_zonas.values():
        if node_id in zona["node_ids"]:
            zona["node_ids"] = [n for n in zona["node_ids"] if n != node_id]
            cambio = True
            print(f"[MAPA] Zona '{zona['nombre']}' desvinculada de {node_id}")
    return cambio


def paquete_valido(raw, topic: str) -> bool:
    if not isinstance(raw, dict):
        return False
    nid = raw.get("node_id")
    if not isinstance(nid, str) or not nid.strip() or len(nid) > 64:
        return False
    if topic.split("/")[1] != nid:
        return False
    if raw.get("zona") is not None and not isinstance(raw.get("zona"), str):
        return False
    for campo in CAMPOS_NUMERICOS:
        valor = raw.get(campo)
        if valor is not None and (isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor)):
            return False
    return all(raw.get(campo) is None or isinstance(raw.get(campo), bool) for campo in CAMPOS_BOOLEANOS)


def procesar_paquete(raw: dict) -> dict:
    global pkt_counter
    pkt_counter += 1

    alertas = []
    for campo, dispara, codigo, _, unidad in REGLAS_ALERTA:
        valor = raw.get(campo)
        if valor is not None and dispara(valor):
            alertas.append(f"{codigo}: {valor}{unidad}" if unidad else codigo)

    niveles = {NIVEL_POR_CODIGO[_codigo(a)] for a in alertas}
    nivel = "CRITICO" if "CRITICO" in niveles else "ADVERTENCIA" if niveles else "OK"

    return {
        **raw,
        "pkt_num":   pkt_counter,
        "server_ts": ahora_iso(),
        "nivel":     nivel,
        "alert":     bool(alertas),
        "alertas":   alertas,
    }


def _codigo(texto: str) -> str:
    return texto.split(":")[0]


def entrada_alerta(alerta_id, nid, nivel, textos, origen, base: dict) -> dict:
    return {
        "id":          alerta_id,
        "node_id":     nid,
        "zona":        base.get("zona"),
        "nivel":       nivel,
        "alertas":     textos,
        "origen":      origen,
        **{campo: base.get(campo) for campo in db.LECTURAS},
        "creado_en":   ahora_iso(),
        "resuelta_en": None,
    }


def actualizar_episodios(nid: str, origen: str, activas: list, base: dict) -> list:
    global _ids_memoria
    eventos = []
    ahora = time.time()
    presentes = {_codigo(texto): (texto, nivel) for texto, nivel in activas}

    with _lock_episodios:
        abiertos = episodios.setdefault((nid, origen), [])
        conocidos = set()
        for episodio in abiertos:
            conocidos |= episodio["codigos"]
            if episodio["codigos"] & set(presentes):
                episodio["visto"] = ahora

        nuevos = [presentes[c] for c in presentes if c not in conocidos]
        if nuevos:
            textos = [texto for texto, _ in nuevos]
            niveles = [nivel for _, nivel in nuevos]
            nivel = "CRITICO" if "CRITICO" in niveles else niveles[0]
            datos = {**base, "node_id": nid, "nivel": nivel, "alertas": textos, "origen": origen}
            alerta_id = db.abrir_alerta(datos)
            if alerta_id is None:
                _ids_memoria += 1
                alerta_id = f"m{_ids_memoria}"
                alertas_sin_bd[alerta_id] = {"datos": datos, "cerrada": False}
            abiertos.append({"id": alerta_id, "codigos": {_codigo(t) for t in textos}, "visto": ahora})
            eventos.append({"type": "alert_log_entry", "entry": entrada_alerta(alerta_id, nid, nivel, textos, origen, base)})

        for episodio in [e for e in abiertos if not e["codigos"] & set(presentes)]:
            if ahora - episodio["visto"] >= CIERRE_ALERTA_S[origen]:
                abiertos.remove(episodio)
                if isinstance(episodio["id"], int):
                    db.cerrar_alerta(episodio["id"])
                elif episodio["id"] in alertas_sin_bd:
                    alertas_sin_bd[episodio["id"]]["cerrada"] = True
                eventos.append({"type": "alerta_resuelta", "id": episodio["id"], "resuelta_en": ahora_iso()})
    return eventos


def guardar_alertas_sin_bd():
    if not alertas_sin_bd:
        return
    with _lock_episodios:
        for mem_id, pendiente in list(alertas_sin_bd.items()):
            alerta_id = db.abrir_alerta(pendiente["datos"])
            if alerta_id is None:
                return
            if pendiente["cerrada"]:
                db.cerrar_alerta(alerta_id)
            for abiertos in episodios.values():
                for episodio in abiertos:
                    if episodio["id"] == mem_id:
                        episodio["id"] = alerta_id
            del alertas_sin_bd[mem_id]
            print(f"[DB] Alerta {mem_id} guardada con id {alerta_id} tras la reconexión")


def sensores_sin_lectura(nid: str, raw: dict) -> list:
    ahora = time.time()
    faltantes = []
    for sensor in nodos_registro.get(nid, {}).get("sensores", []):
        clave = (nid, CAMPO_POR_SENSOR[sensor])
        if raw.get(clave[1]) is not None:
            ultima_lectura[clave] = ahora
            continue
        if ahora - ultima_lectura.setdefault(clave, ahora) > SENSOR_SIN_LECTURA_S:
            faltantes.append(f"SENSOR_SIN_LECTURA_{sensor.upper()}")
    return faltantes


def registrar_alertas(processed: dict) -> list:
    activas = [(texto, NIVEL_POR_CODIGO.get(_codigo(texto), "ADVERTENCIA")) for texto in processed["alertas"]]
    return actualizar_episodios(processed["node_id"], "umbral", activas, processed)


def olvidar_nodo(nid: str):
    with _lock_episodios:
        for clave in [k for k in episodios if k[0] == nid]:
            for episodio in episodios.pop(clave):
                if isinstance(episodio["id"], int):
                    db.cerrar_alerta(episodio["id"])
                else:
                    alertas_sin_bd.pop(episodio["id"], None)
    for clave in [k for k in ultima_lectura if k[0] == nid]:
        del ultima_lectura[clave]


def cargar_episodios():
    for alerta in db.alertas_abiertas():
        clave = (alerta["node_id"], alerta["origen"])
        episodios.setdefault(clave, []).append({
            "id": alerta["id"],
            "codigos": {_codigo(t) for t in alerta["alertas"]},
            "visto": time.time(),
        })


def _log_paquete(processed: dict, atraso_s: float = 0):
    partes = []
    for campo in CAMPO_POR_SENSOR.values():
        valor = processed.get(campo)
        if valor is None:
            continue
        partes.append(f"{campo}={'SI' if valor is True else 'NO' if valor is False else valor}")
    atraso = f"  (atrasada {atraso_s:.0f}s)" if atraso_s else ""
    print(f"[PKT #{processed['pkt_num']:04d}] {processed['node_id']}: {'  '.join(partes)}{atraso}")
    if processed["alert"]:
        print(f"  *** {' | '.join(processed['alertas'])}")


def msg_nodos_config() -> str:
    return json.dumps({"type": "nodos_config", "nodos": lista_nodos_registro(), "pendientes": lista_pendientes()})


def msg_node_status() -> str:
    return json.dumps({"type": "node_status", "nodes": dict(nodos_estado)})


def msg_mapa_config() -> str:
    return json.dumps({"type": "mapa_config", "zonas": list(mapa_zonas.values())})


def msg_config() -> str:
    return json.dumps({"type": "config", "umbrales": analisis.LIMITES, "revision_dias": REVISION_DIAS,
                       "sensor_sin_lectura_s": SENSOR_SIN_LECTURA_S})


def msg_alarma() -> str:
    return json.dumps({"type": "alarma_estado", "silenciada": db.alarma_silenciada()})


def msg_revisiones() -> str:
    return json.dumps({"type": "revisiones_resumen", "dias_limite": REVISION_DIAS, "zonas": db.resumen_revisiones()})


def msg_analisis_resumen() -> str:
    nodos = []
    for r in ultimo_analisis.values():
        nodos.append({
            "node_id": r["node_id"], "zona": r["zona"],
            "estado": r["estado"], "actualizado": r["actualizado"],
            "variables": [{k: v[k] for k in ("campo", "etiqueta", "estado", "mensaje")} for v in r["variables"]],
        })
    return json.dumps({"type": "analisis_resumen", "nodos": nodos})


def en_hilo(funcion, *args):
    return _loop.run_in_executor(None, funcion, *args)


async def broadcast(msg: str):
    if not dashboards:
        return
    dead = set()
    for ws in dashboards:
        try:
            await ws.send(msg)
        except Exception:
            dead.add(ws)
    dashboards.difference_update(dead)


async def difundir_eventos(eventos: list):
    for evento in eventos:
        await broadcast(json.dumps(evento))


def ejecutar_analisis() -> list:
    global ultimo_analisis
    eventos = []
    nuevos = {}
    ahora = time.time()
    ventana = (analisis.HISTORIA_DIAS + 1) * analisis.DIA_S
    for info in db.nodos_con_mediciones(analisis.HISTORIA_DIAS + 1):
        nid = info["node_id"]
        if nid not in nodos_registro:
            eventos += actualizar_episodios(nid, "analisis", [], {"zona": nid})
            continue
        zona = nodos_registro[nid]["zona"] or nid
        resultado = analisis.analizar_nodo(db.serie_15min(nid, ahora - ventana), ahora)
        nuevos[nid] = {"node_id": nid, "zona": zona, "actualizado": ahora_iso(), **resultado}
        eventos += actualizar_episodios(nid, "analisis", resultado["alertas"], {"zona": zona})
    ultimo_analisis = nuevos
    return eventos


async def tarea_analisis():
    while True:
        try:
            eventos = await en_hilo(ejecutar_analisis)
            await difundir_eventos(eventos)
            await broadcast(msg_analisis_resumen())
        except Exception as e:
            print(f"[ANALISIS ERROR] {e}")
        await asyncio.sleep(ANALISIS_CADA_S)


async def tarea_mantenimiento():
    while True:
        try:
            await en_hilo(db.depurar_mediciones, RETENCION_DIAS)
            purgar_sesiones()
        except Exception as e:
            print(f"[MANTENIMIENTO ERROR] {e}")
        await asyncio.sleep(6 * 3600)


async def watchdog_nodos():
    while True:
        await asyncio.sleep(WATCHDOG_TICK_S)
        await en_hilo(guardar_alertas_sin_bd)
        ahora = datetime.now(timezone.utc)
        cambio = False
        eventos = []
        for nid, info in list(nodos_estado.items()):
            if not info.get("online"):
                continue
            try:
                last = datetime.fromisoformat(info["last_seen"])
            except (KeyError, TypeError, ValueError):
                continue
            if (ahora - last).total_seconds() > NODO_TIMEOUT_S:
                info["online"] = False
                cambio = True
                print(f"[WATCHDOG] {nid} sin datos por >{NODO_TIMEOUT_S:.0f}s -> offline")
                eventos += actualizar_episodios(nid, "sistema", [("NODO_SIN_DATOS", "ADVERTENCIA")], info)
        if cambio:
            await broadcast(msg_node_status())
        await difundir_eventos(eventos)


def _en_loop(coro):
    asyncio.run_coroutine_threadsafe(coro, _loop)


def _on_connect(client, userdata, flags, rc, properties):
    if not rc.is_failure:
        print(f"[MQTT] Conectado a {MQTT_HOST}:{MQTT_PORT}")
        client.subscribe(MQTT_TOPIC_SUB)
        print(f"[MQTT] Suscrito a {MQTT_TOPIC_SUB}")
    else:
        print(f"[MQTT] Error de conexión (rc={rc})")


def _on_message(client, userdata, msg):
    try:
        raw = json.loads(msg.payload.decode())
        if not paquete_valido(raw, msg.topic):
            print(f"[MQTT] Paquete descartado en {msg.topic}")
            return
        nid = raw["node_id"]
        raw = {k: v for k, v in raw.items() if k in CAMPOS_PERMITIDOS}

        if nid not in nodos_registro:
            if anotar_pendiente(nid, raw.get("zona"), sensores_de_paquete(raw)):
                print(f"[NODOS] Nodo nuevo detectado, espera aprobación: {nid}")
                _en_loop(broadcast(msg_nodos_config()))
            guardar_lectura_pendiente(client, raw)
            return

        reg = nodos_registro[nid]
        faltantes = [s for s in sensores_de_paquete(raw) if s not in reg["sensores"]]
        nuevo = bool(faltantes)
        if faltantes:
            registrar_nodo(nid, reg["zona"], reg["sensores"] + faltantes)
            print(f"[NODOS] Sensores agregados a {nid}: {', '.join(faltantes)}")
        raw["zona"] = nodos_registro[nid]["zona"]
        raw = filtrar_por_sensores(raw, nodos_registro[nid]["sensores"])

        nodos_estado[nid] = {
            "online":    True,
            "last_seen": ahora_iso(),
            "zona":      raw.get("zona", "—"),
        }

        processed = procesar_paquete(raw)

        edad = raw.get("edad_s") or 0
        if edad > EDAD_ATRASADA_S:
            processed["medido_en"] = datetime.now(timezone.utc) - timedelta(seconds=edad)
            processed["alertas"] = [f"{a} (lectura de hace {edad / 60:.0f} min)" for a in processed["alertas"]]
            db.guardar_medicion(processed)
            eventos = registrar_alertas(processed)
            _log_paquete(processed, edad)
            enviar_ack(client, processed)
            _en_loop(difundir_eventos(eventos))
            return

        faltantes = sensores_sin_lectura(nid, raw)
        if faltantes:
            processed["alertas"] += faltantes
            processed["alert"] = True
            if processed["nivel"] == "OK":
                processed["nivel"] = "ADVERTENCIA"

        db.guardar_medicion(processed)
        eventos = registrar_alertas(processed) + actualizar_episodios(nid, "sistema", [], processed)
        buffer_datos.append(processed)
        _log_paquete(processed)
        enviar_ack(client, processed)

        _en_loop(broadcast(json.dumps(processed)))
        _en_loop(difundir_eventos(eventos))
        _en_loop(broadcast(msg_node_status()))
        if nuevo:
            _en_loop(broadcast(msg_nodos_config()))

    except Exception as e:
        print(f"[MQTT ERROR] {e}")


def enviar_ack(client, processed: dict):
    client.publish(f"cimubb/{processed['node_id']}/ack",
                   json.dumps({"status": "OK", "pkt_num": processed["pkt_num"], "nivel": processed["nivel"]}))


def guardar_lectura_pendiente(client, raw: dict):
    processed = procesar_paquete(raw)
    edad = raw.get("edad_s") or 0
    if edad > EDAD_ATRASADA_S:
        processed["medido_en"] = datetime.now(timezone.utc) - timedelta(seconds=edad)
    db.guardar_medicion(processed)
    enviar_ack(client, processed)


def _on_disconnect(client, userdata, flags, rc, properties):
    print(f"[MQTT] Desconectado del broker (rc={rc})")


async def atender_comando(cmd: dict, ws, sesion: dict):
    accion = cmd.get("cmd")

    if accion == "probar_alarma":
        print("[ALARMA] Prueba de alarma")
        await broadcast(json.dumps({"type": "alarma_estado", "prueba": True, "segundos": PRUEBA_ALARMA_S}))

    elif accion in ("crear_nodo", "editar_nodo"):
        nid = str(cmd.get("node_id") or "").strip()[:64]
        zona = str(cmd.get("zona") or "").strip() or "—"
        sensores = [s for s in (cmd.get("sensores") or []) if s in SENSORES_VALIDOS]
        if accion == "crear_nodo" and nid in nodos_registro:
            await ws.send(json.dumps({"type": "error_comando", "mensaje": f"Ya existe un nodo con el ID {nid}"}))
        elif accion == "editar_nodo" and nid not in nodos_registro:
            await ws.send(json.dumps({"type": "error_comando", "mensaje": f"No existe el nodo {nid}"}))
        elif nid:
            registrar_nodo(nid, zona, sensores)
            print(f"[NODOS] Nodo {'creado' if accion == 'crear_nodo' else 'editado'}: {nid} ({zona})")
            await broadcast(msg_nodos_config())
            await broadcast(msg_node_status())

    elif accion == "eliminar_nodo":
        nid = cmd.get("node_id")
        if nid:
            nodos_registro.pop(nid, None)
            nodos_estado.pop(nid, None)
            await en_hilo(olvidar_nodo, nid)
            restantes = [p for p in buffer_datos if p.get("node_id") != nid]
            buffer_datos.clear()
            buffer_datos.extend(restantes)
            await en_hilo(db.dar_de_baja_nodo, nid)
            print(f"[NODOS] Nodo dado de baja: {nid}")
            await broadcast(msg_nodos_config())
            await broadcast(msg_node_status())
            if quitar_nodo_de_zonas(nid):
                await broadcast(msg_mapa_config())

    elif accion == "aceptar_nodo":
        nid = str(cmd.get("node_id") or "")
        info = nodos_pendientes.get(nid)
        if info:
            registrar_nodo(nid, info["zona"], info["sensores"])
            print(f"[NODOS] Nodo aceptado como nuevo: {nid} ({sesion['usuario']})")
            await broadcast(msg_nodos_config())
            await broadcast(msg_node_status())

    elif accion == "reemplazar_nodo":
        nid = str(cmd.get("node_id") or "")
        anterior = str(cmd.get("reemplaza") or "")
        if nid not in nodos_pendientes or anterior not in nodos_registro:
            await ws.send(json.dumps({"type": "error_comando", "mensaje": "Ese nodo ya no está disponible."}))
        elif not await en_hilo(db.reemplazar_nodo, nid, anterior, sesion["usuario_id"]):
            await ws.send(json.dumps({"type": "error_comando", "mensaje": "No se pudo guardar el reemplazo."}))
        else:
            traspasar_nodo(anterior, nid)
            print(f"[NODOS] {nid} reemplaza a {anterior} ({sesion['usuario']})")
            await broadcast(msg_nodos_config())
            await broadcast(msg_node_status())
            await broadcast(msg_mapa_config())
            await difundir_eventos(await en_hilo(ejecutar_analisis))
            await broadcast(msg_analisis_resumen())

    elif accion == "cerrar_sesion":
        sesiones.pop(sesion["token"], None)

    elif accion == "guardar_zona":
        zona = sanear_zona(cmd.get("zona"))
        if zona:
            zona["node_ids"] = [n for n in dict.fromkeys(zona["node_ids"]) if n in nodos_registro]
            mapa_zonas[zona["id"]] = zona
            db.guardar_zona(zona)
            await broadcast(msg_mapa_config())

    elif accion == "eliminar_zona":
        zid = str(cmd.get("id") or "")
        if zid in mapa_zonas:
            zona = mapa_zonas.pop(zid)
            db.eliminar_zona(zid)
            print(f"[MAPA] Zona eliminada: {zona['nombre']}")
            await broadcast(msg_mapa_config())

    elif accion == "reconocer_alarma":
        ids = await en_hilo(db.reconocer_criticas, sesion["usuario_id"])
        if ids:
            print(f"[ALARMA] Reconocida por {sesion['usuario']}")
            await broadcast(json.dumps({"type": "alertas_reconocidas", "ids": ids, "reconocida_en": ahora_iso(),
                                        "reconocida_por": sesion["nombre"]}))
        await broadcast(await en_hilo(msg_alarma))

    elif accion == "listar_usuarios":
        await enviar_usuarios(ws)

    elif accion in ("guardar_usuario", "cambiar_estado_usuario"):
        funcion = guardar_usuario if accion == "guardar_usuario" else cambiar_estado_usuario
        error, usuario_id = await en_hilo(funcion, cmd, sesion)
        if error:
            await ws.send(json.dumps({"type": "usuario_error", "mensaje": error}))
            return
        await actualizar_sesiones_de(usuario_id, sesion)
        await enviar_usuarios(ws, "Cambios guardados")

    elif accion == "cambiar_mi_clave":
        error = await cambiar_mi_clave(cmd, sesion, ip_cliente(ws))
        if error:
            await ws.send(json.dumps({"type": "perfil_error", "mensaje": error}))
        else:
            await ws.send(json.dumps({"type": "perfil_ok",
                                      "mensaje": "Tu clave quedó cambiada. Si tenías la sesión abierta en otro equipo, se cerró."}))

    elif accion == "obtener_revisiones":
        zona_id = str(cmd.get("zona_id") or "")
        await ws.send(json.dumps({"type": "revisiones_zona", "zona_id": zona_id,
                                  "revisiones": await en_hilo(db.obtener_revisiones, zona_id)}))

    elif accion == "obtener_foto":
        foto = await en_hilo(db.obtener_foto, int(cmd.get("id")))
        await ws.send(json.dumps({"type": "foto_revision", "id": cmd.get("id"), "foto": foto}))

    elif accion == "obtener_analisis":
        detalle = ultimo_analisis.get(str(cmd.get("node_id") or ""))
        await ws.send(json.dumps({"type": "analisis_detalle", "detalle": detalle}))


def bloqueado(registro: dict, ip: str, maximo: int) -> bool:
    datos = registro.get(ip)
    if datos and time.time() >= datos["hasta"]:
        del registro[ip]
        return False
    return bool(datos) and datos["fallos"] >= maximo


def anotar_fallo(registro: dict, ip: str, bloqueo_s: int):
    datos = registro.setdefault(ip, {"fallos": 0, "hasta": 0})
    datos["fallos"] += 1
    datos["hasta"] = time.time() + bloqueo_s


def purgar_sesiones():
    ahora = time.time()
    for token in [t for t, s in sesiones.items() if s["expira"] <= ahora]:
        del sesiones[token]
    for ip in [ip for ip, d in fallos_login.items() if ahora >= d["hasta"]]:
        del fallos_login[ip]


def entero(valor):
    return valor if isinstance(valor, int) and not isinstance(valor, bool) else None


def guardar_usuario(cmd: dict, sesion: dict):
    usuario_id = entero(cmd.get("id"))
    usuario = str(cmd.get("usuario") or "").strip().lower()
    nombre = str(cmd.get("nombre") or "").strip()[:64]
    rol = cmd.get("rol")
    clave = cmd.get("clave") if isinstance(cmd.get("clave"), str) else ""
    if len(nombre) < 2:
        return "Escribe el nombre de la persona.", None
    if rol not in ROLES:
        return "Elige un rol.", None
    if clave and len(clave) < CLAVE_MIN:
        return f"La clave debe tener al menos {CLAVE_MIN} caracteres.", None
    clave_hash = claves.hash_clave(clave) if clave else None

    if usuario_id is None:
        if not PATRON_USUARIO.match(usuario):
            return "El usuario debe tener de 3 a 32 caracteres: letras minúsculas, números, punto o guion.", None
        if not clave_hash:
            return "Escribe una clave para el usuario nuevo.", None
        if db.buscar_usuario(usuario):
            return f"Ya existe el usuario «{usuario}».", None
        if not db.crear_usuario(usuario, nombre, rol, clave_hash):
            return "No se pudo guardar el usuario.", None
        print(f"[USUARIOS] Usuario creado por {sesion['usuario']}: {usuario} ({rol})")
        return None, None

    actual = db.usuario_por_id(usuario_id)
    if not actual:
        return "Ese usuario ya no existe.", None
    if actual["rol"] == "admin" and rol != "admin" and actual["activo"] and db.admins_activos() <= 1:
        return "Debe quedar al menos un administrador activo.", None
    if not db.editar_usuario(usuario_id, nombre, rol, clave_hash):
        return "No se pudo guardar el usuario.", None
    print(f"[USUARIOS] Usuario editado por {sesion['usuario']}: {actual['usuario']} ({rol})")
    return None, usuario_id


def cambiar_estado_usuario(cmd: dict, sesion: dict):
    usuario_id = entero(cmd.get("id"))
    activo = cmd.get("activo") is True
    actual = db.usuario_por_id(usuario_id) if usuario_id is not None else None
    if not actual:
        return "Ese usuario ya no existe.", None
    if not activo and usuario_id == sesion["usuario_id"]:
        return "No puedes desactivar tu propio usuario.", None
    if not activo and actual["rol"] == "admin" and actual["activo"] and db.admins_activos() <= 1:
        return "Debe quedar al menos un administrador activo.", None
    if not db.cambiar_estado_usuario(usuario_id, activo):
        return "No se pudo cambiar el estado del usuario.", None
    print(f"[USUARIOS] Usuario {'activado' if activo else 'desactivado'} por {sesion['usuario']}: {actual['usuario']}")
    return None, usuario_id


async def cambiar_mi_clave(cmd: dict, sesion: dict, ip: str):
    actual = cmd.get("actual")
    nueva = cmd.get("nueva") if isinstance(cmd.get("nueva"), str) else ""
    if len(nueva) < CLAVE_MIN:
        return f"La clave nueva debe tener al menos {CLAVE_MIN} caracteres."
    if nueva == actual:
        return "La clave nueva debe ser distinta de la actual."
    if bloqueado(fallos_login, ip, INTENTOS_MAX_IP):
        return "Demasiados intentos desde esta red. Espera 5 minutos."
    if not await en_hilo(verificar_credenciales, sesion["usuario"], actual):
        anotar_fallo(fallos_login, ip, BLOQUEO_IP_S)
        await asyncio.sleep(1)
        return "La clave actual no es correcta."
    if not await en_hilo(db.cambiar_clave, sesion["usuario_id"], await en_hilo(claves.hash_clave, nueva)):
        return "No se pudo cambiar la clave."
    await cerrar_sesiones_de(sesion["usuario_id"], sesion["token"])
    print(f"[USUARIOS] {sesion['usuario']} cambió su clave")
    return None


async def enviar_usuarios(ws, aviso: str = ""):
    usuarios = await en_hilo(db.obtener_usuarios)
    await ws.send(json.dumps({"type": "usuarios", "usuarios": usuarios, "aviso": aviso}))


async def cerrar_sesiones_de(usuario_id: int, salvo=None):
    tokens = [t for t, s in sesiones.items() if s["usuario_id"] == usuario_id and t != salvo]
    for token in tokens:
        del sesiones[token]
    for ws, token in list(conexiones.items()):
        if token in tokens:
            await ws.close(4001, "sesion terminada")


async def actualizar_sesiones_de(usuario_id, sesion: dict):
    if usuario_id is None:
        return
    datos = await en_hilo(db.usuario_por_id, usuario_id)
    if usuario_id == sesion["usuario_id"] and datos and datos["rol"] == sesion["rol"]:
        for s in sesiones.values():
            if s["usuario_id"] == usuario_id:
                s["nombre"] = datos["nombre"]
        return
    await cerrar_sesiones_de(usuario_id)


def abrir_sesion(usuario: dict) -> dict:
    token = secrets.token_urlsafe(24)
    sesiones[token] = {"token": token, "usuario_id": usuario["id"], "usuario": usuario["usuario"],
                       "nombre": usuario["nombre"], "rol": usuario["rol"],
                       "expira": time.time() + SESION_HORAS * 3600}
    return sesiones[token]


def sesion_vigente(token):
    sesion = sesiones.get(token) if isinstance(token, str) else None
    return sesion if sesion and sesion["expira"] > time.time() else None


def verificar_credenciales(usuario, clave):
    if not isinstance(usuario, str) or not isinstance(clave, str) or not usuario.strip() or not clave:
        return None
    encontrado = db.buscar_usuario(usuario.strip().lower()[:32])
    correcta = claves.clave_correcta(clave, encontrado["clave_hash"] if encontrado else claves.HASH_FALSO)
    return encontrado if encontrado and correcta and encontrado["activo"] else None


async def ingresar(cmd: dict, ip: str):
    sesion = sesion_vigente(cmd.get("token"))
    if sesion:
        return sesion, None
    if bloqueado(fallos_login, ip, INTENTOS_MAX_IP):
        return None, "Demasiados intentos desde esta red. Espera 5 minutos."
    if cmd.get("token") and not cmd.get("usuario"):
        return None, "La sesión expiró. Ingresa de nuevo."
    usuario = await en_hilo(verificar_credenciales, cmd.get("usuario"), cmd.get("clave"))
    if usuario:
        fallos_login.pop(ip, None)
        print(f"[SESION] Ingreso de {usuario['usuario']} ({ROLES[usuario['rol']]}) desde {ip}")
        return abrir_sesion(usuario), None
    anotar_fallo(fallos_login, ip, BLOQUEO_IP_S)
    await asyncio.sleep(1)
    return None, "Usuario o clave incorrectos."


def crear_usuario_inicial():
    if db.contar_usuarios() != 0:
        return
    if not ADMIN_PASSWORD:
        print("[SEGURIDAD] No hay usuarios y falta ADMIN_PASSWORD: nadie podrá ingresar al dashboard")
        return
    if db.crear_usuario("admin", "Administrador", "admin", claves.hash_clave(ADMIN_PASSWORD)):
        print("[USUARIOS] Usuario inicial 'admin' creado con la clave de ADMIN_PASSWORD")


def decodificar_foto(texto):
    try:
        foto = base64.b64decode(texto, validate=True)
    except (TypeError, ValueError, binascii.Error):
        return None
    return foto if 0 < len(foto) <= FOTO_MAX_BYTES and foto[:3] == b"\xff\xd8\xff" else None


def armar_revision(cmd: dict, sesion: dict):
    zona = mapa_zonas.get(str(cmd.get("zona_id") or ""))
    if not zona:
        return None, "Este equipo ya no existe en el mapa."
    respuestas = cmd.get("checklist")
    items = CHECKLIST[zona["tipo"]]
    if not isinstance(respuestas, dict) or any(not isinstance(respuestas.get(i["id"]), bool) for i in items):
        return None, "Responde todos los puntos de la lista."
    foto = decodificar_foto(cmd.get("foto"))
    if foto is None:
        return None, "Falta la foto o no es válida."

    checklist = [{"texto": i["texto"], "ok": respuestas[i["id"]]} for i in items]
    estado = "falla" if cmd.get("falla") is True else "ok" if all(c["ok"] for c in checklist) else "observacion"
    return {
        "zona_id": zona["id"], "zona_nombre": zona["nombre"], "tipo": zona["tipo"],
        "usuario_id": sesion["usuario_id"], "inspector": sesion["nombre"], "estado": estado, "checklist": checklist, "comentario": str(cmd.get("comentario") or "").strip()[:COMENTARIO_MAX],
        "foto": foto,
    }, None


async def atender_inspeccion(cmd: dict, ws, ip: str):
    accion = cmd.get("cmd")

    if accion == "info_equipo":
        zona = mapa_zonas.get(str(cmd.get("zona_id") or ""))
        if not zona:
            await ws.send(json.dumps({"type": "equipo_no_existe"}))
            return
        await ws.send(json.dumps({"type": "equipo", "nombre": zona["nombre"], "tipo": zona["tipo"],
                                  "piso": zona["piso"], "checklist": CHECKLIST[zona["tipo"]]}))

    elif accion == "sesion":
        sesion = sesion_vigente(cmd.get("token"))
        await ws.send(json.dumps({"type": "sesion", "nombre": sesion["nombre"] if sesion else None}))

    elif accion == "cerrar_sesion":
        sesiones.pop(cmd.get("token"), None)

    elif accion == "guardar_revision":
        sesion, error = await ingresar(cmd, ip)
        if error:
            await ws.send(json.dumps({"type": "revision_error", "mensaje": error, "ingresar": True}))
            return
        revision, error = armar_revision(cmd, sesion)
        if error:
            await ws.send(json.dumps({"type": "revision_error", "mensaje": error}))
            return
        if not await en_hilo(db.guardar_revision, revision):
            await ws.send(json.dumps({"type": "revision_error", "mensaje": "No se pudo guardar. Inténtalo de nuevo."}))
            return
        print(f"[QR] Revisión de {revision['zona_nombre']} por {sesion['usuario']}: {revision['estado']}")
        await ws.send(json.dumps({"type": "revision_ok", "estado": revision["estado"],
                                  "token": sesion["token"], "nombre": sesion["nombre"]}))
        await broadcast(await en_hilo(msg_revisiones))


def ip_cliente(ws) -> str:
    ip = ws.remote_address[0]
    reenviada = ws.request_headers.get("X-Real-IP")
    if reenviada and ip in ("127.0.0.1", "::1"):
        return reenviada
    return ip


async def handler_inspeccion(ws):
    ip = ip_cliente(ws)
    try:
        async for raw_msg in ws:
            try:
                cmd = json.loads(raw_msg)
                if isinstance(cmd, dict):
                    await atender_inspeccion(cmd, ws, ip)
            except Exception as e:
                print(f"[QR] Comando ignorado: {e}")
    except ConnectionClosed:
        pass


def origen_permitido(ws) -> bool:
    origen = ws.request_headers.get("Origin")
    if not origen:
        return True
    host = (ws.request_headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
    return urlparse(origen).hostname == host


async def enviar_estado_inicial(ws):
    if buffer_datos:
        await ws.send(json.dumps({"type": "history", "data": list(buffer_datos)[-50:]}))
    await ws.send(json.dumps({"type": "alert_log", "data": await en_hilo(db.obtener_alertas, 50)}))
    await ws.send(msg_nodos_config())
    await ws.send(msg_mapa_config())
    await ws.send(msg_node_status())
    await ws.send(msg_config())
    await ws.send(await en_hilo(msg_alarma))
    await ws.send(await en_hilo(msg_revisiones))
    await ws.send(msg_analisis_resumen())


async def handler_dashboard(ws):
    addr = ws.remote_address
    ip = ip_cliente(ws)
    token = None
    fallos = 0
    try:
        async for raw_msg in ws:
            try:
                cmd = json.loads(raw_msg)
            except ValueError:
                continue
            if not isinstance(cmd, dict):
                continue

            sesion = sesion_vigente(token)
            if sesion is None:
                if token:
                    token = None
                    dashboards.discard(ws)
                    conexiones.pop(ws, None)
                    await ws.send(json.dumps({"type": "login_error", "mensaje": "Tu sesión terminó. Ingresa de nuevo."}))
                if cmd.get("cmd") != "login":
                    continue
                sesion, error = await ingresar(cmd, ip)
                if error:
                    fallos += 1
                    await ws.send(json.dumps({"type": "login_error", "mensaje": error}))
                    if fallos >= LOGIN_MAX_FALLOS:
                        break
                    continue
                token = sesion["token"]
                conexiones[ws] = token
                await ws.send(json.dumps({"type": "login_ok", "token": token, "usuario_id": sesion["usuario_id"],
                                          "usuario": sesion["usuario"], "nombre": sesion["nombre"], "rol": sesion["rol"]}))
                await enviar_estado_inicial(ws)
                dashboards.add(ws)
                print(f"[DASH] Sesión iniciada ({sesion['usuario']}): {addr}")
                continue

            if cmd.get("cmd") in COMANDOS_ADMIN and sesion["rol"] != "admin":
                await ws.send(json.dumps({"type": "error_comando", "mensaje": "Tu usuario no tiene permiso para esta acción."}))
                continue
            try:
                await atender_comando(cmd, ws, sesion)
            except Exception as e:
                print(f"[DASH] Comando ignorado: {e}")
    except ConnectionClosed:
        pass
    finally:
        dashboards.discard(ws)
        conexiones.pop(ws, None)


async def handler_conexion(ws):
    if not origen_permitido(ws):
        print(f"[WS] Conexión rechazada desde otro origen: {ws.request_headers.get('Origin')}")
        await ws.close(1008, "origen no permitido")
        return
    if getattr(ws, "path", "/").startswith("/inspeccion"):
        await handler_inspeccion(ws)
    else:
        await handler_dashboard(ws)


async def main():
    global _loop, mqtt_client
    _loop = asyncio.get_running_loop()

    db.conectar()
    cargar_nodos_registro()
    cargar_zonas()
    cargar_episodios()
    crear_usuario_inicial()

    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USER:
        mqtt_client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
    mqtt_client.on_connect    = _on_connect
    mqtt_client.on_message    = _on_message
    mqtt_client.on_disconnect = _on_disconnect

    mqtt_client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
    mqtt_client.loop_start()

    print(f"\n{'='*55}")
    print("  Backend IoT — Sistema Prevención Incendios CIMUBB")
    print(f"  MQTT subscriber: {MQTT_HOST}:{MQTT_PORT}")
    print(f"  WebSocket dashboard: ws://{WS_HOST}:{WS_PORT}")
    if db.conectado():
        print(f"  PostgreSQL: {db.DB_USER}@{db.DB_HOST}:{db.DB_PORT}/{db.DB_NAME}")
    print(f"{'='*55}\n")

    asyncio.create_task(watchdog_nodos())
    asyncio.create_task(tarea_analisis())
    asyncio.create_task(tarea_mantenimiento())

    async with _ws_serve(handler_conexion, WS_HOST, WS_PORT):
        print("[WS] Esperando conexiones del dashboard...\n")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
