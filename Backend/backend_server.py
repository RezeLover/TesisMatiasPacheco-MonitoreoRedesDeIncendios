import asyncio
import base64
import binascii
import hmac
import json
import math
import os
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
import db

MQTT_HOST      = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT      = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER      = os.getenv("MQTT_USER", "")
MQTT_PASSWORD  = os.getenv("MQTT_PASSWORD", "")
MQTT_TOPIC_SUB = "cimubb/+/sensores"

WS_HOST = "0.0.0.0"
WS_PORT = 8766

BUFFER_SIZE = 200

NODO_TIMEOUT_S  = 60.0
WATCHDOG_TICK_S = 10.0

UMBRAL_TEMP    = analisis.LIMITES["temperatura"]
UMBRAL_HUM     = analisis.LIMITES["humedad"]
UMBRAL_PRESION = analisis.LIMITES["presion_bar"]
UMBRAL_HUMO    = analisis.LIMITES["humo_ppm"]

ANALISIS_CADA_S   = 900
PREFIJO_DEMO      = "Demo-"
EDAD_ATRASADA_S   = 10
CIERRE_ALERTA_S   = {"umbral": 30, "sistema": 0, "analisis": 1800}

REVISION_DIAS    = 30
INSPECCION_PIN   = os.getenv("INSPECCION_PIN", "")
PIN_MAX_FALLOS   = 5
PIN_BLOQUEO_S    = 300
FOTO_MAX_BYTES   = 500 * 1024
COMENTARIO_MAX   = 500

ADMIN_PASSWORD       = os.getenv("ADMIN_PASSWORD", "")
VISOR_PASSWORD       = os.getenv("VISOR_PASSWORD", "")
SESION_HORAS         = 12
LOGIN_MAX_FALLOS     = 5
SENSOR_SIN_LECTURA_S = int(os.getenv("SENSOR_SIN_LECTURA_S", "300"))
PRUEBA_ALARMA_S = 8
INTENTOS_MAX_IP      = 10
BLOQUEO_IP_S         = 300
RETENCION_DIAS       = int(os.getenv("RETENCION_DIAS", "90"))

COMANDOS_ADMIN = {"probar_alarma", "crear_nodo", "editar_nodo", "eliminar_nodo",
                  "guardar_zona", "eliminar_zona", "reconocer_alarma"}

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
mapa_zonas     = {}
mqtt_client    = None
_loop          = None

episodios        = {}
ultimo_analisis  = {}
fallos_pin       = {}
fallos_login     = {}
sesiones         = {}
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


def registrar_nodo(node_id: str, zona, sensores: list):
    zona = str(zona or "—").strip()[:64] or "—"
    nodos_registro[node_id] = {"zona": zona, "sensores": sensores}
    db.guardar_nodo(node_id, zona, sensores)
    nodos_estado.setdefault(node_id, _estado_inicial(zona))["zona"] = zona


def cargar_nodos_registro():
    for n in db.obtener_nodos():
        nodos_registro[n["node_id"]] = {"zona": n["zona"], "sensores": n["sensores"]}
        nodos_estado.setdefault(n["node_id"], _estado_inicial(n["zona"]))
    if nodos_registro:
        print(f"[NODOS] {len(nodos_registro)} nodo(s) cargados del registro")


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
    quitar_nodo_de_zonas([nid for nid in {n for z in mapa_zonas.values() for n in z["node_ids"]} if nid not in nodos_registro])


def quitar_nodo_de_zonas(node_ids: list) -> bool:
    cambio = False
    for zona in mapa_zonas.values():
        restantes = [n for n in zona["node_ids"] if n not in node_ids]
        if len(restantes) != len(zona["node_ids"]):
            zona["node_ids"] = restantes
            db.guardar_zona(zona)
            cambio = True
            print(f"[MAPA] Zona '{zona['nombre']}' desvinculada de {', '.join(n for n in node_ids if n not in restantes)}")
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
    return json.dumps({"type": "nodos_config", "nodos": lista_nodos_registro()})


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
            "node_id": r["node_id"], "zona": r["zona"], "demo": r["demo"],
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
    ventana = (analisis.HISTORIA_DIAS + 1) * analisis.DIA_S
    for info in db.nodos_con_mediciones(analisis.HISTORIA_DIAS + 1):
        nid = info["node_id"]
        demo = nid.startswith(PREFIJO_DEMO)
        referencia = info["ultima"] if demo else time.time()
        zona = f"Demostración {nid[-2:]}" if demo else nodos_registro.get(nid, {}).get("zona", nid)
        resultado = analisis.analizar_nodo(db.serie_15min(nid, referencia - ventana), referencia)
        nuevos[nid] = {"node_id": nid, "zona": zona, "demo": demo, "actualizado": ahora_iso(), **resultado}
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

        nuevo = nid not in nodos_registro
        if nuevo:
            registrar_nodo(nid, raw.get("zona", "—"), sensores_de_paquete(raw))
            print(f"[NODOS] Nodo detectado y registrado: {nid}")
        else:
            reg = nodos_registro[nid]
            faltantes = [s for s in sensores_de_paquete(raw) if s not in reg["sensores"]]
            if faltantes:
                registrar_nodo(nid, reg["zona"], reg["sensores"] + faltantes)
                nuevo = True
                print(f"[NODOS] Sensores agregados a {nid}: {', '.join(faltantes)}")
            raw["zona"] = nodos_registro[nid]["zona"]
            raw = filtrar_por_sensores(raw, nodos_registro[nid]["sensores"])

        nodos_estado[nid] = {
            "online":    True,
            "last_seen": ahora_iso(),
            "zona":      raw.get("zona", "—"),
        }

        processed = procesar_paquete(raw)
        ack = json.dumps({"status": "OK", "pkt_num": processed["pkt_num"], "nivel": processed["nivel"]})

        edad = raw.get("edad_s") or 0
        if edad > EDAD_ATRASADA_S:
            processed["medido_en"] = datetime.now(timezone.utc) - timedelta(seconds=edad)
            processed["alertas"] = [f"{a} (lectura de hace {edad / 60:.0f} min)" for a in processed["alertas"]]
            db.guardar_medicion(processed)
            eventos = registrar_alertas(processed)
            _log_paquete(processed, edad)
            client.publish(f"cimubb/{nid}/ack", ack)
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
        client.publish(f"cimubb/{nid}/ack", ack)

        _en_loop(broadcast(json.dumps(processed)))
        _en_loop(difundir_eventos(eventos))
        _en_loop(broadcast(msg_node_status()))
        if nuevo:
            _en_loop(broadcast(msg_nodos_config()))

    except Exception as e:
        print(f"[MQTT ERROR] {e}")


def _on_disconnect(client, userdata, flags, rc, properties):
    print(f"[MQTT] Desconectado del broker (rc={rc})")


async def atender_comando(cmd: dict, ws):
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
            db.eliminar_nodo(nid)
            print(f"[NODOS] Nodo eliminado: {nid}")
            await broadcast(msg_nodos_config())
            await broadcast(msg_node_status())
            if quitar_nodo_de_zonas([nid]):
                await broadcast(msg_mapa_config())

    elif accion == "cerrar_sesion":
        sesiones.pop(cmd.get("token"), None)

    elif accion == "guardar_zona":
        zona = sanear_zona(cmd.get("zona"))
        if zona:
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
        await en_hilo(db.reconocer_criticas)
        await broadcast(await en_hilo(msg_alarma))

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


def pin_bloqueado(ip: str) -> bool:
    return bloqueado(fallos_pin, ip, PIN_MAX_FALLOS)


def pin_correcto(ip: str, pin) -> bool:
    if isinstance(pin, str) and INSPECCION_PIN and hmac.compare_digest(pin.encode(), INSPECCION_PIN.encode()):
        fallos_pin.pop(ip, None)
        return True
    anotar_fallo(fallos_pin, ip, PIN_BLOQUEO_S)
    return False


def purgar_sesiones():
    ahora = time.time()
    for token in [t for t, s in sesiones.items() if s["expira"] <= ahora]:
        del sesiones[token]
    for registro in (fallos_pin, fallos_login):
        for ip in [ip for ip, d in registro.items() if ahora >= d["hasta"]]:
            del registro[ip]


def decodificar_foto(texto):
    try:
        foto = base64.b64decode(texto, validate=True)
    except (TypeError, ValueError, binascii.Error):
        return None
    return foto if 0 < len(foto) <= FOTO_MAX_BYTES and foto[:3] == b"\xff\xd8\xff" else None


def armar_revision(cmd: dict):
    zona = mapa_zonas.get(str(cmd.get("zona_id") or ""))
    if not zona:
        return None, "Este equipo ya no existe en el mapa."
    inspector = str(cmd.get("inspector") or "").strip()[:64]
    if len(inspector) < 2:
        return None, "Escribe tu nombre."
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
        "zona_id": zona["id"], "zona_nombre": zona["nombre"], "tipo": zona["tipo"], "inspector": inspector,
        "estado": estado, "checklist": checklist, "comentario": str(cmd.get("comentario") or "").strip()[:COMENTARIO_MAX],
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

    elif accion == "guardar_revision":
        if pin_bloqueado(ip):
            await ws.send(json.dumps({"type": "revision_error", "mensaje": "Demasiados intentos. Espera 5 minutos."}))
            return
        if not pin_correcto(ip, cmd.get("pin")):
            await ws.send(json.dumps({"type": "revision_error", "mensaje": "PIN incorrecto."}))
            return
        revision, error = armar_revision(cmd)
        if error:
            await ws.send(json.dumps({"type": "revision_error", "mensaje": error}))
            return
        if not await en_hilo(db.guardar_revision, revision):
            await ws.send(json.dumps({"type": "revision_error", "mensaje": "No se pudo guardar. Inténtalo de nuevo."}))
            return
        print(f"[QR] Revisión de {revision['zona_nombre']} por {revision['inspector']}: {revision['estado']}")
        await ws.send(json.dumps({"type": "revision_ok", "estado": revision["estado"]}))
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


def verificar_login(cmd: dict):
    token = cmd.get("token")
    sesion = sesiones.get(token) if isinstance(token, str) else None
    if sesion and sesion["expira"] > time.time():
        return sesion["rol"], token
    clave = cmd.get("clave")
    if isinstance(clave, str) and clave:
        for rol, secreto in (("admin", ADMIN_PASSWORD), ("visor", VISOR_PASSWORD)):
            if secreto and hmac.compare_digest(clave.encode(), secreto.encode()):
                token = secrets.token_urlsafe(24)
                sesiones[token] = {"rol": rol, "expira": time.time() + SESION_HORAS * 3600}
                return rol, token
    return None, None


async def atender_login(cmd: dict, ws, ip: str, fallos: int):
    if bloqueado(fallos_login, ip, INTENTOS_MAX_IP):
        await ws.send(json.dumps({"type": "login_error", "mensaje": "Demasiados intentos desde esta red. Espera 5 minutos."}))
        return None, None, fallos
    rol, token = verificar_login(cmd)
    if rol:
        fallos_login.pop(ip, None)
        return rol, token, fallos
    if not cmd.get("token"):
        anotar_fallo(fallos_login, ip, BLOQUEO_IP_S)
    await asyncio.sleep(1)
    mensaje = "La sesión expiró. Ingresa la clave." if cmd.get("token") else "Clave incorrecta."
    await ws.send(json.dumps({"type": "login_error", "mensaje": mensaje}))
    return None, None, fallos + 1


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
    rol = None
    fallos = 0
    try:
        async for raw_msg in ws:
            try:
                cmd = json.loads(raw_msg)
            except ValueError:
                continue
            if not isinstance(cmd, dict):
                continue

            if rol is None:
                if cmd.get("cmd") != "login":
                    continue
                rol, token, fallos = await atender_login(cmd, ws, ip, fallos)
                if not rol:
                    if fallos >= LOGIN_MAX_FALLOS:
                        break
                    continue
                await ws.send(json.dumps({"type": "login_ok", "rol": rol, "token": token}))
                await enviar_estado_inicial(ws)
                dashboards.add(ws)
                print(f"[DASH] Sesión iniciada ({rol}): {addr}")
                continue

            if cmd.get("cmd") in COMANDOS_ADMIN and rol != "admin":
                await ws.send(json.dumps({"type": "error_comando", "mensaje": "Tu sesión es de solo lectura."}))
                continue
            try:
                await atender_comando(cmd, ws)
            except Exception as e:
                print(f"[DASH] Comando ignorado: {e}")
    except ConnectionClosed:
        pass
    finally:
        dashboards.discard(ws)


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
    if not ADMIN_PASSWORD:
        print("[SEGURIDAD] Falta ADMIN_PASSWORD: nadie podrá administrar el dashboard")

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
