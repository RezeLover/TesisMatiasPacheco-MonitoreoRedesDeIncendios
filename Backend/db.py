import base64
import json
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import psycopg2

DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = int(os.getenv("DB_PORT", "5432"))
DB_NAME     = os.getenv("DB_NAME", "cimubb")
DB_USER     = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")

MAX_INTENTOS      = 5
RECONEXION_CADA_S = 10
MAX_PENDIENTES    = 20000

LECTURAS = [
    "temperatura", "humedad", "presion_bar", "humo_ppm", "detector_activo", "fuga_detectada",
    "gabinete_abierto", "llama_detectada", "acceso_obstruido", "extintor_presente",
]

LECTURAS_NUEVAS = ["gabinete_abierto", "llama_detectada", "acceso_obstruido", "extintor_presente"]

COLUMNAS_MEDICION = ["node_id", "nivel"] + LECTURAS + ["medido_en"]

RELACIONES = [
    ("mediciones", "fk_mediciones_nodo", "node_id", "nodos (node_id)", "ON UPDATE CASCADE ON DELETE RESTRICT"),
    ("alertas",    "fk_alertas_nodo",    "node_id", "nodos (node_id)", "ON UPDATE CASCADE ON DELETE RESTRICT"),
    ("revisiones", "fk_revisiones_zona", "zona_id", "mapa_zonas (id)", "ON UPDATE CASCADE ON DELETE SET NULL"),
]

conn = None
_lock = threading.RLock()
_ultimo_intento = 0.0
_pendientes = deque(maxlen=MAX_PENDIENTES)
_nodos_sin_guardar = {}


def _abrir():
    global conn
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, database=DB_NAME,
        user=DB_USER, password=DB_PASSWORD,
        connect_timeout=5
    )
    conn.autocommit = True


def conectar():
    for intento in range(MAX_INTENTOS):
        try:
            _abrir()
            print(f"[DB] Conectado a PostgreSQL: {DB_USER}@{DB_HOST}:{DB_PORT}/{DB_NAME}")
            _crear_tablas()
            return True
        except psycopg2.OperationalError as e:
            print(f"[DB] Intento {intento+1}/{MAX_INTENTOS} falló: {e}")
            if intento < MAX_INTENTOS - 1:
                time.sleep(2)
    print("[DB] No se pudo conectar a PostgreSQL — se seguirá reintentando")
    return False


def conectado():
    return conn is not None


def _soltar():
    global conn, _ultimo_intento
    try:
        if conn:
            conn.close()
    except psycopg2.Error:
        pass
    conn = None
    _ultimo_intento = 0.0


def _reconectar() -> bool:
    global conn, _ultimo_intento
    if time.time() - _ultimo_intento < RECONEXION_CADA_S:
        return False
    _ultimo_intento = time.time()
    try:
        _abrir()
        _crear_tablas()
    except psycopg2.Error as e:
        conn = None
        print(f"[DB] Sigue sin conexión: {e}")
        return False
    print(f"[DB] Conexión restablecida ({len(_pendientes)} mediciones pendientes)")
    _vaciar_pendientes()
    return True


def _vaciar_pendientes():
    for node_id, datos in list(_nodos_sin_guardar.items()):
        if _guardar_nodo(datos) is None:
            return
        _nodos_sin_guardar.pop(node_id, None)
    while _pendientes:
        datos = _pendientes.popleft()
        if _insertar("mediciones", COLUMNAS_MEDICION, datos, "No se pudo guardar medición") is None:
            _pendientes.appendleft(datos)
            return


def _crear_tablas():
    conn.autocommit = False
    try:
        with conn.cursor() as cursor:
            _definir_tablas(cursor)
            _definir_relaciones(cursor)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = True
    print("[DB] Tablas 'usuarios', 'alertas', 'mediciones', 'nodos', 'mapa_zonas', 'zona_nodos', "
          "'reemplazos_nodo' y 'revisiones' verificadas")


def _definir_tablas(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id SERIAL PRIMARY KEY,
            usuario VARCHAR(32) NOT NULL UNIQUE,
            nombre VARCHAR(64) NOT NULL,
            clave_hash TEXT NOT NULL,
            rol VARCHAR(16) NOT NULL CHECK (rol IN ('admin', 'operador')),
            activo BOOLEAN NOT NULL DEFAULT TRUE,
            creado_en TIMESTAMPTZ DEFAULT now(),
            actualizado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alertas (
            id SERIAL PRIMARY KEY,
            node_id VARCHAR(64),
            zona VARCHAR(64),
            nivel VARCHAR(20),
            alertas TEXT[],
            temperatura FLOAT,
            humedad FLOAT,
            presion_bar FLOAT,
            humo_ppm INT,
            detector_activo BOOLEAN,
            fuga_detectada BOOLEAN,
            creado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    for columna in LECTURAS_NUEVAS:
        cursor.execute(f"ALTER TABLE alertas ADD COLUMN IF NOT EXISTS {columna} BOOLEAN")

    cursor.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'alertas' AND column_name = 'resuelta_en'
    """)
    primera_migracion = cursor.fetchone() is None
    cursor.execute("ALTER TABLE alertas ADD COLUMN IF NOT EXISTS origen VARCHAR(12) NOT NULL DEFAULT 'umbral'")
    cursor.execute("ALTER TABLE alertas ADD COLUMN IF NOT EXISTS resuelta_en TIMESTAMPTZ")
    cursor.execute("ALTER TABLE alertas ADD COLUMN IF NOT EXISTS reconocida_en TIMESTAMPTZ")
    cursor.execute("""
        ALTER TABLE alertas ADD COLUMN IF NOT EXISTS reconocida_por INT
        REFERENCES usuarios (id) ON UPDATE CASCADE ON DELETE RESTRICT
    """)
    if primera_migracion:
        cursor.execute("UPDATE alertas SET resuelta_en = creado_en")
    quitar_datos_simulados(cursor)

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_alertas_creado_en ON alertas (creado_en DESC)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS mediciones (
            id BIGSERIAL PRIMARY KEY,
            node_id VARCHAR(64) NOT NULL,
            nivel VARCHAR(20),
            temperatura FLOAT,
            humedad FLOAT,
            presion_bar FLOAT,
            humo_ppm INT,
            detector_activo BOOLEAN,
            fuga_detectada BOOLEAN,
            gabinete_abierto BOOLEAN,
            llama_detectada BOOLEAN,
            acceso_obstruido BOOLEAN,
            extintor_presente BOOLEAN,
            medido_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mediciones_nodo_fecha ON mediciones (node_id, medido_en DESC)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS nodos (
            node_id VARCHAR(64) PRIMARY KEY,
            zona VARCHAR(64) NOT NULL,
            sensores TEXT[] NOT NULL,
            estado VARCHAR(10) NOT NULL DEFAULT 'activo' CHECK (estado IN ('pendiente', 'activo', 'baja')),
            creado_en TIMESTAMPTZ DEFAULT now(),
            actualizado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS mapa_zonas (
            id VARCHAR(32) PRIMARY KEY,
            nombre VARCHAR(64) NOT NULL,
            tipo VARCHAR(20) NOT NULL,
            x REAL NOT NULL,
            y REAL NOT NULL,
            w REAL NOT NULL,
            h REAL NOT NULL,
            piso SMALLINT NOT NULL DEFAULT 1,
            creado_en TIMESTAMPTZ DEFAULT now(),
            actualizado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("ALTER TABLE mapa_zonas ADD COLUMN IF NOT EXISTS piso SMALLINT NOT NULL DEFAULT 1")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS revisiones (
            id SERIAL PRIMARY KEY,
            zona_id VARCHAR(32),
            zona_nombre VARCHAR(64) NOT NULL,
            tipo VARCHAR(20) NOT NULL,
            inspector VARCHAR(64) NOT NULL,
            estado VARCHAR(20) NOT NULL,
            checklist TEXT NOT NULL,
            comentario TEXT,
            foto BYTEA NOT NULL,
            creado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("""
        ALTER TABLE revisiones ADD COLUMN IF NOT EXISTS usuario_id INT
        REFERENCES usuarios (id) ON UPDATE CASCADE ON DELETE RESTRICT
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_revisiones_zona ON revisiones (zona_id, creado_en DESC)")


def _definir_relaciones(cursor):
    cursor.execute("""
        ALTER TABLE nodos ADD COLUMN IF NOT EXISTS estado VARCHAR(10) NOT NULL DEFAULT 'activo'
        CHECK (estado IN ('pendiente', 'activo', 'baja'))
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS zona_nodos (
            zona_id VARCHAR(32) NOT NULL REFERENCES mapa_zonas (id) ON UPDATE CASCADE ON DELETE CASCADE,
            node_id VARCHAR(64) NOT NULL REFERENCES nodos (node_id) ON UPDATE CASCADE ON DELETE CASCADE,
            PRIMARY KEY (zona_id, node_id)
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_zona_nodos_nodo ON zona_nodos (node_id)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS reemplazos_nodo (
            id SERIAL PRIMARY KEY,
            node_id VARCHAR(64) NOT NULL REFERENCES nodos (node_id) ON UPDATE CASCADE ON DELETE RESTRICT,
            id_anterior VARCHAR(64) NOT NULL,
            usuario_id INT REFERENCES usuarios (id) ON UPDATE CASCADE ON DELETE RESTRICT,
            realizado_en TIMESTAMPTZ DEFAULT now()
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_alertas_nodo ON alertas (node_id)")

    if _tiene_columna(cursor, "mapa_zonas", "node_ids"):
        cursor.execute("""
            INSERT INTO zona_nodos (zona_id, node_id)
            SELECT DISTINCT z.id, n.node_id
            FROM mapa_zonas z
            CROSS JOIN LATERAL unnest(z.node_ids) AS v(node_id)
            JOIN nodos n ON n.node_id = v.node_id
            ON CONFLICT DO NOTHING
        """)
        cursor.execute("ALTER TABLE mapa_zonas DROP COLUMN node_ids")
        print("[DB] Nodos de cada zona traspasados a la tabla zona_nodos")

    for tabla, nombre, columna, destino, politica in RELACIONES:
        if _tiene_restriccion(cursor, nombre):
            continue
        if tabla == "revisiones":
            cursor.execute("ALTER TABLE revisiones ALTER COLUMN zona_id DROP NOT NULL")
            cursor.execute("""
                UPDATE revisiones r SET zona_id = NULL
                WHERE zona_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM mapa_zonas z WHERE z.id = r.zona_id)
            """)
        else:
            cursor.execute(f"""
                INSERT INTO nodos (node_id, zona, sensores, estado)
                SELECT t.node_id, '—', '{{}}', 'baja'
                FROM {tabla} t
                WHERE t.node_id IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM nodos n WHERE n.node_id = t.node_id)
                GROUP BY t.node_id
            """)
        cursor.execute(f"ALTER TABLE {tabla} ADD CONSTRAINT {nombre} FOREIGN KEY ({columna}) "
                       f"REFERENCES {destino} {politica}")
        print(f"[DB] Clave foránea {nombre} creada")


def _tiene_columna(cursor, tabla: str, columna: str) -> bool:
    cursor.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s
    """, (tabla, columna))
    return cursor.fetchone() is not None


def _tiene_restriccion(cursor, nombre: str) -> bool:
    cursor.execute("""
        SELECT 1 FROM pg_constraint
        WHERE conname = %s AND connamespace = current_schema()::regnamespace
    """, (nombre,))
    return cursor.fetchone() is not None


def _correr(sql: str, params: tuple, error: str, devolver: bool = False):
    with _lock:
        for _ in range(2):
            if conn is None and not _reconectar():
                return None
            try:
                with conn.cursor() as cursor:
                    cursor.execute(sql, params or None)
                    return cursor.fetchall() if devolver else True
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                print(f"[DB ERROR] {error}: conexión perdida ({e})")
                _soltar()
            except Exception as e:
                print(f"[DB ERROR] {error}: {e}")
                return False
        return None


def _ejecutar(sql: str, params: tuple, error: str):
    return _correr(sql, params, error)


def _consultar(sql: str, params: tuple, error: str) -> list:
    return _correr(sql, params, error, devolver=True) or []


def _insertar(tabla: str, columnas: list, datos: dict, error: str):
    marcas = ", ".join(["%s"] * len(columnas))
    return _ejecutar(f"INSERT INTO {tabla} ({', '.join(columnas)}) VALUES ({marcas})",
                     tuple(datos.get(c) for c in columnas), error)


def _en_transaccion(pasos: list, error: str) -> bool:
    with _lock:
        if conn is None and not _reconectar():
            return False
        try:
            with conn.cursor() as cursor:
                cursor.execute("BEGIN")
                for sql, params in pasos:
                    cursor.execute(sql, params)
                cursor.execute("COMMIT")
            return True
        except psycopg2.Error as e:
            print(f"[DB ERROR] {error}: {e}")
            try:
                with conn.cursor() as cursor:
                    cursor.execute("ROLLBACK")
            except psycopg2.Error:
                _soltar()
            return False


def quitar_datos_simulados(cursor):
    if _tiene_columna(cursor, "mediciones", "simulado"):
        cursor.execute("""
            DELETE FROM nodos WHERE node_id IN (
                SELECT node_id FROM mediciones GROUP BY node_id HAVING bool_and(simulado))
        """)
        cursor.execute("DELETE FROM mediciones WHERE simulado AND node_id NOT LIKE 'Demo-%'")
        cursor.execute("ALTER TABLE mediciones DROP COLUMN simulado")
        print("[DB] Datos de nodos simulados eliminados de mediciones")
    if _tiene_columna(cursor, "alertas", "simulado"):
        cursor.execute("DELETE FROM alertas WHERE simulado")
        cursor.execute("ALTER TABLE alertas DROP COLUMN simulado")
        print("[DB] Alertas simuladas eliminadas")


def _iso(fecha):
    return fecha.isoformat() if fecha else None


def abrir_alerta(datos: dict):
    columnas = ["node_id", "zona", "nivel", "alertas", "origen"] + LECTURAS
    marcas = ", ".join(["%s"] * len(columnas))
    filas = _consultar(f"INSERT INTO alertas ({', '.join(columnas)}) VALUES ({marcas}) RETURNING id",
                       tuple(datos.get(c) for c in columnas), "No se pudo guardar alerta")
    return filas[0][0] if filas else None


def cerrar_alerta(alerta_id: int):
    _ejecutar("UPDATE alertas SET resuelta_en = now() WHERE id = %s", (alerta_id,), "No se pudo cerrar alerta")


def alertas_abiertas() -> list:
    filas = _consultar("SELECT id, node_id, origen, alertas FROM alertas WHERE resuelta_en IS NULL", (),
                       "No se pudieron obtener alertas abiertas")
    return [{"id": r[0], "node_id": r[1], "origen": r[2], "alertas": r[3] or []} for r in filas]


def reconocer_criticas(usuario_id: int) -> list:
    filas = _consultar("""
        UPDATE alertas SET reconocida_en = now(), reconocida_por = %s
        WHERE resuelta_en IS NULL AND nivel = 'CRITICO' AND reconocida_en IS NULL
        RETURNING id
    """, (usuario_id,), "No se pudo reconocer la alarma")
    return [f[0] for f in filas]


def alarma_silenciada() -> bool:
    filas = _consultar("""
        SELECT count(*), count(*) FILTER (WHERE reconocida_en IS NULL)
        FROM alertas
        WHERE resuelta_en IS NULL AND nivel = 'CRITICO'
    """, (), "No se pudo consultar la alarma")
    return bool(filas) and filas[0][0] > 0 and filas[0][1] == 0


def guardar_medicion(processed: dict):
    datos = {
        **processed,
        "medido_en": processed.get("medido_en") or datetime.now(timezone.utc),
    }
    if _insertar("mediciones", COLUMNAS_MEDICION, datos, "No se pudo guardar medición") is None:
        _pendientes.append(datos)


def obtener_alertas(limite: int = 50) -> list:
    columnas = ["id", "node_id", "zona", "nivel", "alertas"] + LECTURAS + [
        "origen", "creado_en", "resuelta_en", "reconocida_en"]
    filas = _consultar(f"""
        SELECT {', '.join('a.' + c for c in columnas)}, u.nombre
        FROM alertas a
        LEFT JOIN usuarios u ON u.id = a.reconocida_por
        ORDER BY a.creado_en DESC
        LIMIT %s
    """, (limite,), "No se pudieron obtener alertas")
    alertas = []
    for fila in filas:
        alerta = dict(zip(columnas + ["reconocida_por"], fila))
        alerta["alertas"] = alerta["alertas"] or []
        for campo in ("creado_en", "resuelta_en", "reconocida_en"):
            alerta[campo] = _iso(alerta[campo])
        alertas.append(alerta)
    return alertas


def depurar_mediciones(dias: int):
    if dias <= 0:
        return
    borradas = _consultar("""
        WITH borradas AS (
            DELETE FROM mediciones WHERE medido_en < now() - make_interval(days => %s) RETURNING 1
        ) SELECT count(*) FROM borradas
    """, (dias,), "No se pudieron depurar las mediciones")
    if borradas and borradas[0][0]:
        print(f"[DB] {borradas[0][0]} mediciones de más de {dias} días eliminadas")


def nodos_con_mediciones(dias: int) -> list:
    desde = datetime.now(timezone.utc) - timedelta(days=dias)
    filas = _consultar("""
        SELECT node_id, max(medido_en)
        FROM mediciones
        WHERE medido_en >= %s
        GROUP BY node_id
        ORDER BY node_id
    """, (desde,), "No se pudieron listar nodos con mediciones")
    return [{"node_id": r[0], "ultima": r[1].timestamp()} for r in filas]


def serie_15min(node_id: str, desde: float) -> list:
    filas = _consultar("""
        SELECT floor(extract(epoch FROM medido_en) / 900) * 900 AS t,
               avg(presion_bar), avg(temperatura), avg(humedad), avg(humo_ppm),
               count(detector_activo), count(*) FILTER (WHERE detector_activo IS FALSE),
               count(gabinete_abierto), count(*) FILTER (WHERE gabinete_abierto IS TRUE)
        FROM mediciones
        WHERE node_id = %s AND medido_en >= to_timestamp(%s)
        GROUP BY 1
        ORDER BY 1
    """, (node_id, desde), "No se pudo obtener la serie del nodo")
    return [
        {"t": float(r[0]), "presion_bar": r[1], "temperatura": r[2], "humedad": r[3], "humo_ppm": r[4],
         "det_total": r[5], "det_fallas": r[6], "gab_total": r[7], "gab_abierto": r[8]}
        for r in filas
    ]


def _guardar_nodo(datos: tuple):
    return _ejecutar("""
        INSERT INTO nodos (node_id, zona, sensores, estado)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (node_id) DO UPDATE
        SET zona = EXCLUDED.zona,
            sensores = EXCLUDED.sensores,
            estado = EXCLUDED.estado,
            actualizado_en = now()
    """, datos, "No se pudo guardar nodo")


def guardar_nodo(node_id: str, zona: str, sensores: list, estado: str = "activo"):
    datos = (node_id, zona, sensores, estado)
    if _guardar_nodo(datos) is None:
        _nodos_sin_guardar[node_id] = datos
    else:
        _nodos_sin_guardar.pop(node_id, None)


def obtener_nodos() -> list:
    filas = _consultar("""
        SELECT node_id, zona, sensores, estado, actualizado_en
        FROM nodos
        WHERE estado <> 'baja'
        ORDER BY node_id
    """, (), "No se pudieron obtener nodos")
    return [{"node_id": r[0], "zona": r[1], "sensores": list(r[2] or []), "estado": r[3], "visto": _iso(r[4])}
            for r in filas]


def dar_de_baja_nodo(node_id: str) -> bool:
    return _en_transaccion([
        ("UPDATE nodos SET estado = 'baja', actualizado_en = now() WHERE node_id = %s", (node_id,)),
        ("DELETE FROM zona_nodos WHERE node_id = %s", (node_id,)),
    ], "No se pudo dar de baja el nodo")


def reemplazar_nodo(nuevo: str, anterior: str, usuario_id: int) -> bool:
    return _en_transaccion([
        ("UPDATE mediciones SET node_id = %s WHERE node_id = %s", (anterior, nuevo)),
        ("UPDATE alertas SET node_id = %s WHERE node_id = %s", (anterior, nuevo)),
        ("UPDATE reemplazos_nodo SET node_id = %s WHERE node_id = %s", (anterior, nuevo)),
        ("DELETE FROM nodos WHERE node_id = %s AND estado = 'pendiente'", (nuevo,)),
        ("UPDATE nodos SET node_id = %s, estado = 'activo', actualizado_en = now() WHERE node_id = %s",
         (nuevo, anterior)),
        ("INSERT INTO reemplazos_nodo (node_id, id_anterior, usuario_id) VALUES (%s, %s, %s)",
         (nuevo, anterior, usuario_id)),
    ], "No se pudo reemplazar el nodo")


def guardar_zona(z: dict) -> bool:
    return _en_transaccion([
        ("""
            INSERT INTO mapa_zonas (id, nombre, tipo, x, y, w, h, piso)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE
            SET nombre = EXCLUDED.nombre,
                tipo = EXCLUDED.tipo,
                x = EXCLUDED.x, y = EXCLUDED.y, w = EXCLUDED.w, h = EXCLUDED.h,
                piso = EXCLUDED.piso,
                actualizado_en = now()
        """, (z["id"], z["nombre"], z["tipo"], z["x"], z["y"], z["w"], z["h"], z["piso"])),
        ("DELETE FROM zona_nodos WHERE zona_id = %s", (z["id"],)),
        ("""
            INSERT INTO zona_nodos (zona_id, node_id)
            SELECT %s, node_id FROM nodos WHERE node_id = ANY(%s::varchar[]) AND estado = 'activo'
        """, (z["id"], z["node_ids"])),
    ], "No se pudo guardar zona del mapa")


def obtener_zonas() -> list:
    filas = _consultar("""
        SELECT z.id, z.nombre, z.tipo, z.x, z.y, z.w, z.h, z.piso,
               coalesce(array_agg(zn.node_id ORDER BY zn.node_id) FILTER (WHERE zn.node_id IS NOT NULL), '{}')
        FROM mapa_zonas z
        LEFT JOIN zona_nodos zn ON zn.zona_id = z.id
        GROUP BY z.id
        ORDER BY z.creado_en, z.id
    """, (), "No se pudieron obtener zonas del mapa")
    return [
        {"id": r[0], "nombre": r[1], "tipo": r[2], "x": r[3], "y": r[4], "w": r[5], "h": r[6],
         "piso": r[7], "node_ids": list(r[8] or [])}
        for r in filas
    ]


def eliminar_zona(zona_id: str):
    _ejecutar("DELETE FROM mapa_zonas WHERE id = %s", (zona_id,), "No se pudo eliminar zona del mapa")


def guardar_revision(r: dict) -> bool:
    return _ejecutar("""
        INSERT INTO revisiones (zona_id, zona_nombre, tipo, usuario_id, inspector, estado, checklist, comentario, foto)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (r["zona_id"], r["zona_nombre"], r["tipo"], r["usuario_id"], r["inspector"], r["estado"],
          json.dumps(r["checklist"], ensure_ascii=False), r["comentario"], psycopg2.Binary(r["foto"])),
        "No se pudo guardar la revisión") is True


def resumen_revisiones() -> dict:
    filas = _consultar("""
        SELECT DISTINCT ON (zona_id) zona_id, inspector, estado, creado_en
        FROM revisiones
        WHERE zona_id IS NOT NULL
        ORDER BY zona_id, creado_en DESC
    """, (), "No se pudo obtener el resumen de revisiones")
    return {r[0]: {"inspector": r[1], "estado": r[2], "fecha": _iso(r[3])} for r in filas}


def obtener_revisiones(zona_id: str, limite: int = 20) -> list:
    filas = _consultar("""
        SELECT id, inspector, estado, checklist, comentario, creado_en
        FROM revisiones
        WHERE zona_id = %s
        ORDER BY creado_en DESC
        LIMIT %s
    """, (zona_id, limite), "No se pudieron obtener las revisiones")
    return [
        {"id": r[0], "inspector": r[1], "estado": r[2], "checklist": json.loads(r[3]),
         "comentario": r[4], "fecha": _iso(r[5])}
        for r in filas
    ]


def obtener_foto(revision_id: int):
    filas = _consultar("SELECT foto FROM revisiones WHERE id = %s", (revision_id,), "No se pudo obtener la foto")
    return base64.b64encode(bytes(filas[0][0])).decode() if filas else None


COLUMNAS_USUARIO = ["id", "usuario", "nombre", "rol", "activo"]


def _usuario_donde(condicion: str, valor):
    filas = _consultar(f"SELECT {', '.join(COLUMNAS_USUARIO)}, clave_hash FROM usuarios WHERE {condicion} = %s",
                       (valor,), "No se pudo buscar el usuario")
    return dict(zip(COLUMNAS_USUARIO + ["clave_hash"], filas[0])) if filas else None


def buscar_usuario(usuario: str):
    return _usuario_donde("usuario", usuario)


def usuario_por_id(usuario_id: int):
    return _usuario_donde("id", usuario_id)


def contar_usuarios():
    filas = _consultar("SELECT count(*) FROM usuarios", (), "No se pudieron contar los usuarios")
    return filas[0][0] if filas else None


def admins_activos() -> int:
    filas = _consultar("SELECT count(*) FROM usuarios WHERE rol = 'admin' AND activo", (),
                       "No se pudieron contar los administradores")
    return filas[0][0] if filas else 0


def obtener_usuarios() -> list:
    filas = _consultar(f"SELECT {', '.join(COLUMNAS_USUARIO)} FROM usuarios ORDER BY NOT activo, nombre", (),
                       "No se pudieron obtener los usuarios")
    return [dict(zip(COLUMNAS_USUARIO, f)) for f in filas]


def crear_usuario(usuario: str, nombre: str, rol: str, clave_hash: str) -> bool:
    return _ejecutar("INSERT INTO usuarios (usuario, nombre, rol, clave_hash) VALUES (%s, %s, %s, %s)",
                     (usuario, nombre, rol, clave_hash), "No se pudo crear el usuario") is True


def editar_usuario(usuario_id: int, nombre: str, rol: str, clave_hash) -> bool:
    return _ejecutar("""
        UPDATE usuarios
        SET nombre = %s, rol = %s, clave_hash = COALESCE(%s, clave_hash), actualizado_en = now()
        WHERE id = %s
    """, (nombre, rol, clave_hash, usuario_id), "No se pudo editar el usuario") is True


def cambiar_clave(usuario_id: int, clave_hash: str) -> bool:
    return _ejecutar("UPDATE usuarios SET clave_hash = %s, actualizado_en = now() WHERE id = %s",
                     (clave_hash, usuario_id), "No se pudo cambiar la clave") is True


def cambiar_estado_usuario(usuario_id: int, activo: bool) -> bool:
    return _ejecutar("UPDATE usuarios SET activo = %s, actualizado_en = now() WHERE id = %s",
                     (activo, usuario_id), "No se pudo cambiar el estado del usuario") is True
