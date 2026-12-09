from collections import defaultdict
from datetime import datetime, timezone
from statistics import median

PASO_S = 900
DIA_S = 86400
FRANJAS = 96

HISTORIA_DIAS = 28
DIAS_MARGEN = 7
EVALUACION_S = 6 * 3600
MIN_COBERTURA = 0.75
TENDENCIA_DIAS = 3
TENDENCIA_MAX_DIAS = 7
COBERTURA_TENDENCIA = 0.8
PRONOSTICO_H = 24
SIN_DATOS_S = 7200
SERIE_DIAS = 7

ALFA_EWMA = 0.1
SIGMAS_LIMITE = 4.0
PERSISTENCIA = 2
FRACCION_DIA_MALO = 0.25
MIN_R2 = 0.6
MAX_DIAS_PROYECCION = 30

FRACCION_FALLAS_DETECTOR = 10 / 1440
MIN_FRANJAS_DETECTOR = 48
FRANJAS_GABINETE = 2
FRACCION_GABINETE = 0.9

LIMITES = {"presion_bar": 1.5, "temperatura": 55.0, "humedad": 20.0, "humo_ppm": 300}
RANGO_FISICO = {"presion_bar": (0, None), "humedad": (0, 100), "humo_ppm": (0, None)}

VARIABLES = [
    {"campo": "presion_bar", "codigo": "PRESION",     "etiqueta": "Presión",     "unidad": "bar", "sentido": -1, "ruido": 0.02, "margen": 0.1,  "decimales": 2},
    {"campo": "temperatura", "codigo": "TEMPERATURA", "etiqueta": "Temperatura", "unidad": "°C",  "sentido": 1,  "ruido": 0.3,  "margen": 2.0,  "decimales": 1},
    {"campo": "humedad",     "codigo": "HUMEDAD",     "etiqueta": "Humedad",     "unidad": "%",   "sentido": -1, "ruido": 1.0,  "margen": 10.0, "decimales": 1},
    {"campo": "humo_ppm",    "codigo": "HUMO",        "etiqueta": "Humo",        "unidad": "ppm", "sentido": 1,  "ruido": 3.0,  "margen": 15.0, "decimales": 0},
]

PRIORIDAD = ["tendencia", "anomalia", "normal", "sin_datos"]


def _texto(valor, decimales):
    return f"{valor:.{decimales}f}".replace(".", ",")


def _texto_limite(valor):
    return _texto(valor, 0 if float(valor).is_integer() else 1)


def _franja(t):
    return int(t % DIA_S) // PASO_S


def _acotar(campo, valor):
    minimo, maximo = RANGO_FISICO.get(campo, (None, None))
    if minimo is not None:
        valor = max(minimo, valor)
    if maximo is not None:
        valor = min(maximo, valor)
    return valor


def _esperado(normal, t):
    return normal["perfil"][_franja(t)]


def _rango_esperado(normal, var, esperado):
    return (round(_acotar(var["campo"], esperado - normal["banda"]), 3),
            round(_acotar(var["campo"], esperado + normal["banda"]), 3))


def _desviacion_robusta(valores):
    centro = median(valores)
    return 1.4826 * median(abs(v - centro) for v in valores)


def _perfil(puntos):
    por_franja = defaultdict(list)
    for t, v in puntos:
        por_franja[_franja(t)].append(v)
    medianas = {f: median(vs) for f, vs in por_franja.items()}
    suave = {}
    for f in medianas:
        vecinos = [medianas[(f + d) % FRANJAS] for d in range(-2, 3) if (f + d) % FRANJAS in medianas]
        suave[f] = sum(vecinos) / len(vecinos)
    return _completar(suave), median(medianas.values()), set(medianas)


def _completar(perfil):
    conocidas = sorted(perfil)
    completo = dict(perfil)
    for f in range(FRANJAS):
        if f in perfil:
            continue
        antes = max((c for c in conocidas if c < f), default=conocidas[-1])
        despues = min((c for c in conocidas if c > f), default=conocidas[0])
        hasta_antes = (f - antes) % FRANJAS
        hasta_despues = (despues - f) % FRANJAS
        completo[f] = (perfil[antes] * hasta_despues + perfil[despues] * hasta_antes) / (hasta_antes + hasta_despues)
    return completo


def _residuos(puntos, perfil, general):
    return [v - perfil.get(_franja(t), general) for t, v in puntos]


def _ewma(valores):
    salida = []
    actual = None
    for v in valores:
        actual = v if actual is None else ALFA_EWMA * v + (1 - ALFA_EWMA) * actual
        salida.append(actual)
    return salida


def _regresion(xs, ys):
    n = len(xs)
    media_x = sum(xs) / n
    media_y = sum(ys) / n
    sxx = sum((x - media_x) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, 0.0
    sxy = sum((x - media_x) * (y - media_y) for x, y in zip(xs, ys))
    pendiente = sxy / sxx
    syy = sum((y - media_y) ** 2 for y in ys)
    r2 = (sxy * sxy) / (sxx * syy) if syy > 0 else 0.0
    return pendiente, r2


def _dias_de(puntos):
    dias = defaultdict(list)
    for p in puntos:
        dias[int((p[0] - puntos[0][0]) // DIA_S)].append(p)
    return [dias[d] for d in sorted(dias)]


def _cubre_el_dia(puntos):
    return len({_franja(t) for t, _ in puntos}) >= MIN_COBERTURA * FRANJAS


def _margen(var, puntos):
    dias = len(puntos) / FRANJAS
    return var["margen"] * max(0.0, (DIAS_MARGEN - dias) / (DIAS_MARGEN - 1))


def _aprender_normal(puntos, var):
    dias = _dias_de(puntos)
    base = []
    while dias and not _cubre_el_dia(base):
        base.extend(dias.pop(0))
    if not _cubre_el_dia(base):
        return None

    perfil, general, _ = _perfil(base)
    suave_base = _ewma(_residuos(base, perfil, general))
    limite = max(SIGMAS_LIMITE * _desviacion_robusta(suave_base), var["ruido"], _margen(var, base))

    aceptados = list(base)
    actual = suave_base[-1]
    for dia in dias:
        fuera = 0
        for residuo in _residuos(dia, perfil, general):
            actual = ALFA_EWMA * residuo + (1 - ALFA_EWMA) * actual
            if abs(actual) > limite:
                fuera += 1
        if fuera / len(dia) <= FRACCION_DIA_MALO:
            aceptados.extend(dia)

    perfil, general, conocidas = _perfil(aceptados)
    residuos = _residuos(aceptados, perfil, general)
    margen = _margen(var, aceptados)
    return {
        "perfil":    perfil,
        "general":   general,
        "conocidas": conocidas,
        "limite":  max(SIGMAS_LIMITE * _desviacion_robusta(_ewma(residuos)), var["ruido"], margen),
        "banda":   max(3 * _desviacion_robusta(residuos), var["ruido"], margen),
    }


def _ventana_tendencia(puntos, ahora):
    ventana = [p for p in puntos if p[0] > ahora - TENDENCIA_DIAS * DIA_S]
    if len(ventana) >= COBERTURA_TENDENCIA * TENDENCIA_DIAS * FRANJAS:
        return ventana, TENDENCIA_DIAS
    ventana = [p for p in puntos if p[0] > ahora - TENDENCIA_MAX_DIAS * DIA_S]
    if len(ventana) >= FRANJAS and ventana[-1][0] - ventana[0][0] >= TENDENCIA_DIAS * DIA_S:
        return ventana, TENDENCIA_MAX_DIAS
    return None, None


def _tendencia(puntos, normal, var, limite, ahora):
    ventana, dias_ventana = _ventana_tendencia(puntos, ahora)
    if not normal or not ventana:
        return None

    xs = [(t - ventana[0][0]) / DIA_S for t, _ in ventana]
    centro = normal["general"]
    ys = [v - _esperado(normal, t) + centro for t, v in ventana]
    pendiente, r2 = _regresion(xs, ys)

    ultimas = [v for t, v in ventana if t > ahora - DIA_S] or [ventana[-1][1]]
    peor = min(ultimas) if var["sentido"] < 0 else max(ultimas)
    margen = var["sentido"] * (limite - peor)

    base = sum(ys) / len(ys) - pendiente * sum(xs) / len(xs)
    resultado = {"pendiente": pendiente, "r2": r2, "peor": peor, "dias": None, "activa": False,
                 "ventana": dias_ventana, "margen": margen, "inicio": ventana[0][0], "base": base,
                 "clara": r2 >= MIN_R2 and abs(pendiente) * dias_ventana >= 2 * var["ruido"]}
    if var["sentido"] * pendiente > 0 and margen > 0:
        resultado["dias"] = margen / abs(pendiente)
        resultado["activa"] = resultado["clara"] and resultado["dias"] <= MAX_DIAS_PROYECCION
    return resultado


def _texto_tendencia(var, tendencia):
    pendiente = tendencia["pendiente"]
    if abs(pendiente) * tendencia["ventana"] < 2 * var["ruido"]:
        return "Tendencia: estable"
    if not tendencia["clara"]:
        return "Tendencia: sin dirección clara"
    verbo = "sube" if pendiente > 0 else "baja"
    return f"Tendencia: {verbo} {_texto(abs(pendiente), max(var['decimales'], 2))} {var['unidad']}/día"


def _pronostico(normal, var, ahora):
    inicio = int(ahora // 3600) * 3600
    salida = []
    for h in range(PRONOSTICO_H + 1):
        t = inicio + h * 3600
        esperado = sum(_esperado(normal, t + i * PASO_S) for i in range(3600 // PASO_S)) / (3600 // PASO_S)
        bajo, alto = _rango_esperado(normal, var, esperado)
        salida.append({"t": t, "bajo": bajo, "alto": alto})
    return salida


def _serie_horaria(puntos, normal, var, ahora):
    grupos = defaultdict(list)
    for t, v in puntos:
        if t > ahora - SERIE_DIAS * DIA_S:
            grupos[int(t // 3600) * 3600].append((t, v))

    serie = []
    for hora in sorted(grupos):
        valores = [v for _, v in grupos[hora]]
        fila = {"t": hora, "v": round(sum(valores) / len(valores), 3)}
        if normal:
            esperados = [_esperado(normal, t) for t, _ in grupos[hora]]
            fila["bajo"], fila["alto"] = _rango_esperado(normal, var, sum(esperados) / len(esperados))
        serie.append(fila)
    return serie


MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def _fecha(t):
    f = datetime.fromtimestamp(t, timezone.utc).astimezone()
    return f"{f.day} de {MESES[f.month - 1]}"


def _sobre_el_limite(var, resultado):
    return var["sentido"] * (resultado["actual"] - resultado["limite"]) > 0


def _mensaje(var, resultado, ahora, con_perfil):
    estado = resultado["estado"]
    etiqueta = var["etiqueta"]
    unidad = var["unidad"]
    if estado == "sin_datos":
        return f"{etiqueta}: sin lecturas en las últimas 2 horas"
    partes = []
    if estado == "tendencia":
        verbo = "baja" if var["sentido"] < 0 else "sube"
        pendiente = _texto(abs(resultado["pendiente_dia"]), max(var["decimales"], 2))
        limite = _texto_limite(resultado["limite"])
        dias = max(1, round(resultado["dias_al_limite"]))
        cuando = "mañana" if dias == 1 else f"el {_fecha(ahora + dias * DIA_S)} ({dias} días)"
        partes.append(f"{etiqueta}: {verbo} {pendiente} {unidad} por día; a este ritmo llega al límite de {limite} {unidad} {cuando}")
    if resultado["anomalia"]:
        partes.append(f"{etiqueta}: está fuera de lo habitual para esta hora del día")
    if partes:
        return ". ".join(partes)
    if _sobre_el_limite(var, resultado):
        return f"{etiqueta}: fuera del límite de operación de {_texto_limite(resultado['limite'])} {unidad}"
    if con_perfil and resultado["rango"]:
        bajo, alto = resultado["rango"]
        if resultado["actual"] > alto:
            return f"{etiqueta}: sobre lo habitual para esta hora"
        if resultado["actual"] < bajo:
            return f"{etiqueta}: bajo lo habitual para esta hora"
        return f"{etiqueta}: dentro de lo habitual para esta hora"
    return f"{etiqueta}: dentro de los límites de operación"


def _datos(var, resultado, tendencia, ahora):
    datos = []
    unidad = var["unidad"]
    if resultado["rango"]:
        bajo, alto = resultado["rango"]
        texto = f"Habitual a esta hora: {_texto(bajo, var['decimales'])} a {_texto(alto, var['decimales'])} {unidad}"
        if resultado["actual"] > alto:
            texto += " (ahora por encima)"
        elif resultado["actual"] < bajo:
            texto += " (ahora por debajo)"
        datos.append({"texto": texto, "alerta": resultado["anomalia"]})
    if tendencia:
        datos.append({"texto": _texto_tendencia(var, tendencia), "alerta": resultado["tendencia"]})
    limite = f"{_texto_limite(resultado['limite'])} {unidad}"
    if _sobre_el_limite(var, resultado):
        datos.append({"texto": f"Fuera del límite de {limite}", "alerta": True})
    elif resultado["tendencia"]:
        dias = max(1, round(resultado["dias_al_limite"]))
        cuando = "mañana" if dias == 1 else f"el {_fecha(ahora + dias * DIA_S)} ({dias} días)"
        datos.append({"texto": f"Llega al límite de {limite} {cuando}", "alerta": True})
    return datos


def analizar_variable(var, filas, ahora):
    puntos = [(f["t"], float(f[var["campo"]])) for f in filas if f.get(var["campo"]) is not None and f["t"] <= ahora]
    limite = LIMITES[var["campo"]]
    resultado = {
        "campo": var["campo"], "codigo": var["codigo"], "etiqueta": var["etiqueta"], "unidad": var["unidad"],
        "decimales": var["decimales"], "sentido": var["sentido"], "limite": limite,
        "estado": "sin_datos", "anomalia": False, "tendencia": False, "actual": None,
        "pendiente_dia": None, "dias_al_limite": None, "r2": None,
        "rango": None, "datos": [],
        "serie": [], "proyeccion": [], "pronostico": [], "linea_tendencia": [],
    }
    if not puntos:
        return None

    resultado["actual"] = round(puntos[-1][1], 3)
    fin_entrenamiento = ahora - EVALUACION_S
    entrenamiento = [p for p in puntos if fin_entrenamiento - HISTORIA_DIAS * DIA_S < p[0] <= fin_entrenamiento]
    normal = _aprender_normal(entrenamiento, var)
    resultado["serie"] = _serie_horaria(puntos, normal, var, ahora)

    if ahora - puntos[-1][0] > SIN_DATOS_S:
        resultado["mensaje"] = _mensaje(var, resultado, ahora, normal is not None)
        return resultado

    resultado["estado"] = "normal"
    if normal and _franja(puntos[-1][0]) in normal["conocidas"]:
        suave = _ewma(_residuos(puntos, normal["perfil"], normal["general"]))
        recientes = suave[-PERSISTENCIA:]
        resultado["anomalia"] = (len(recientes) == PERSISTENCIA
                                 and all(var["sentido"] * s > normal["limite"] for s in recientes))
        if resultado["anomalia"]:
            resultado["estado"] = "anomalia"
    if _sobre_el_limite(var, resultado):
        resultado["estado"] = "anomalia"

    if normal:
        bajo, alto = _rango_esperado(normal, var, _esperado(normal, puntos[-1][0]))
        resultado["rango"] = [round(bajo, 3), round(alto, 3)]
        resultado["pronostico"] = _pronostico(normal, var, ahora)

    tendencia = _tendencia(puntos, normal, var, limite, ahora)
    if tendencia:
        resultado["pendiente_dia"] = round(tendencia["pendiente"], 4)
        resultado["r2"] = round(tendencia["r2"], 3)
        if tendencia["clara"]:
            inicio = tendencia["inicio"]
            fin = puntos[-1][0]
            resultado["linea_tendencia"] = [
                {"t": inicio, "v": round(tendencia["base"], 3)},
                {"t": fin, "v": round(tendencia["base"] + tendencia["pendiente"] * (fin - inicio) / DIA_S, 3)},
            ]
        if tendencia["activa"]:
            resultado["tendencia"] = True
            resultado["estado"] = "tendencia"
            resultado["dias_al_limite"] = round(tendencia["dias"], 1)
            ultimo = puntos[-1][0]
            resultado["proyeccion"] = [
                {"t": ultimo, "v": round(tendencia["peor"], 3)},
                {"t": ultimo + int(tendencia["dias"] * DIA_S), "v": limite},
            ]

    resultado["datos"] = _datos(var, resultado, tendencia, ahora)
    resultado["mensaje"] = _mensaje(var, resultado, ahora, normal is not None)
    return resultado


def _regla_detector(filas, ahora):
    ultimas = [f for f in filas if ahora - DIA_S < f["t"] <= ahora and f.get("det_total")]
    if len(ultimas) < MIN_FRANJAS_DETECTOR:
        return None
    total = sum(f["det_total"] for f in ultimas)
    fallas = sum(f["det_fallas"] for f in ultimas)
    fraccion = fallas / total
    return {
        "codigo": "DETECTOR_INTERMITENTE",
        "etiqueta": "Detector de humo",
        "activa": fraccion > FRACCION_FALLAS_DETECTOR,
        "mensaje": f"Detector de humo: {_texto(fraccion * 100, 1)} % de lecturas sin respuesta en 24 h",
    }


def _regla_gabinete(filas, ahora):
    con_datos = [f for f in filas if f["t"] <= ahora and f.get("gab_total")]
    if not con_datos:
        return None
    completas = [f for f in con_datos if f["t"] + PASO_S <= ahora][-FRANJAS_GABINETE:]
    en_curso = [f for f in con_datos if f["t"] + PASO_S > ahora]
    seguidas = (len(completas) == FRANJAS_GABINETE
                and completas[1]["t"] - completas[0]["t"] == PASO_S
                and ahora - completas[1]["t"] <= 2 * PASO_S)
    abierto = (seguidas
               and all(f["gab_abierto"] / f["gab_total"] >= FRACCION_GABINETE for f in completas + en_curso))
    return {
        "codigo": "GABINETE_ABIERTO_PROLONGADO",
        "etiqueta": "Gabinete",
        "activa": abierto,
        "mensaje": "Gabinete: abierto por más de 30 minutos" if abierto else "Gabinete: sin aperturas prolongadas",
    }


def analizar_nodo(filas, ahora):
    desde = ahora - (HISTORIA_DIAS + 1) * DIA_S
    filas = [f for f in filas if f["t"] >= desde]

    variables = [r for r in (analizar_variable(v, filas, ahora) for v in VARIABLES) if r]
    reglas = [r for r in (_regla_detector(filas, ahora), _regla_gabinete(filas, ahora)) if r]

    alertas = []
    for r in variables:
        if r["tendencia"]:
            alertas.append((f"TENDENCIA_{r['codigo']}: {r['mensaje'].split('. ')[0]}", "PREVENTIVA"))
        if r["anomalia"]:
            alertas.append((f"ANOMALIA_{r['codigo']}: {r['etiqueta']}: está fuera de lo habitual para esta hora del día", "PREVENTIVA"))
    for r in reglas:
        if r["activa"]:
            alertas.append((f"{r['codigo']}: {r['mensaje']}", "PREVENTIVA"))

    estados = [r["estado"] for r in variables]
    if any(r["activa"] for r in reglas):
        estados.append("anomalia")
    estado = next((e for e in PRIORIDAD if e in estados), "sin_datos")
    return {"estado": estado, "variables": variables, "reglas": reglas, "alertas": alertas}
