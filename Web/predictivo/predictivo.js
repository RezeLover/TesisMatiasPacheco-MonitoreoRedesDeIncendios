(() => {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ANCHO = 640;
  const ALTO = 220;
  const M = { izq: 50, der: 16, arr: 14, aba: 28 };
  const HORA_MS = 3600000;
  const DIA_MS = 86400000;
  const MAX_PROYECCION_MS = 14 * DIA_MS;
  const HUECO_MS = 6 * HORA_MS;
  const ANCHO_HUECO = 30;
  const SEPARACION_ETIQUETAS = 48;

  const ESTADOS = {
    tendencia:   { texto: 'Tendencia hacia el límite', clase: 'warn',   icono: '!' },
    anomalia:    { texto: 'Fuera de lo normal',        clase: 'warn',   icono: '!' },
    normal:      { texto: 'Normal',                    clase: 'ok',     icono: '✓' },
    sin_datos:   { texto: 'Sin datos recientes',       clase: 'off',    icono: '–' },
  };

  let resumen = [];
  let selId = null;
  let detalle = null;
  let graficos = 0;

  const visible = () => document.getElementById('viewPred').classList.contains('visible');
  const ordenados = () => [...resumen].sort((a, b) => a.zona.localeCompare(b.zona));

  function svg(tag, atributos, padre) {
    const el = document.createElementNS(SVG_NS, tag);
    Object.entries(atributos).forEach(([k, v]) => el.setAttribute(k, v));
    if (padre) padre.append(el);
    return el;
  }

  function numero(valor, decimales) {
    return valor.toFixed(decimales).replace('.', ',');
  }

  function pill(estado) {
    const e = ESTADOS[estado] || ESTADOS.sin_datos;
    const el = crear('span', `pd-pill ${e.clase}`);
    el.append(crear('span', 'pd-pill-ico', e.icono), crear('span', '', e.texto));
    return el;
  }

  function pedirDetalle() {
    if (selId) enviarComando({ cmd: 'obtener_analisis', node_id: selId });
  }

  function seleccionar(id) {
    selId = id;
    detalle = null;
    renderLista();
    renderDetalle(true);
    pedirDetalle();
  }

  function renderLista() {
    const lista = document.getElementById('predLista');
    lista.innerHTML = '';
    const cabecera = crear('div', 'lat-cab');
    cabecera.append(crear('div', 'pd-titulo', 'Nodos analizados'), botonLateral('pred', 'izq'));
    lista.append(cabecera);
    if (!resumen.length) {
      lista.append(crear('div', 'pd-vacio', 'Todavía no hay mediciones guardadas para analizar.'));
      return;
    }
    ordenados().forEach(n => {
      const boton = crear('button', `pd-nodo${n.node_id === selId ? ' sel' : ''}`);
      boton.append(crear('b', '', n.zona), crear('div', 'pd-nodo-id', n.node_id), pill(n.estado));
      boton.addEventListener('click', () => seleccionar(n.node_id));
      lista.append(boton);
    });
  }

  function renderDetalle(cargando) {
    const main = document.getElementById('predMain');
    main.innerHTML = '';
    if (!selId) {
      main.append(crear('div', 'pd-vacio grande', 'Elige un nodo de la lista para ver su análisis.'));
      return;
    }
    if (!detalle) {
      main.append(crear('div', 'pd-vacio grande', cargando ? 'Cargando análisis…' : 'Este nodo todavía no tiene análisis.'));
      return;
    }

    const cabecera = crear('div', 'pd-cab');
    const titulo = crear('div');
    const hora = new Date(detalle.actualizado).toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    titulo.append(
      crear('h2', 'pd-h2', detalle.zona),
      crear('div', 'pd-sub', `${detalle.node_id}, analizado a las ${hora}`),
    );
    cabecera.append(titulo, pill(detalle.estado));
    main.append(cabecera);

    if (detalle.reglas.length) {
      const reglas = crear('div', 'pd-reglas');
      detalle.reglas.forEach(r => {
        const fila = crear('div', 'pd-regla');
        fila.append(pill(r.activa ? 'anomalia' : 'normal'), crear('span', '', r.mensaje));
        reglas.append(fila);
      });
      main.append(reglas);
    }

    const grilla = crear('div', 'pd-grilla');
    detalle.variables.forEach(v => grilla.append(tarjeta(v)));
    main.append(grilla);
  }

  function tarjeta(v) {
    const caja = crear('section', 'pd-tarjeta');
    const cabecera = crear('div', 'pd-tarjeta-cab');
    const titulo = crear('div');
    titulo.append(crear('h3', 'pd-h3', v.etiqueta));
    if (v.actual !== null) {
      const lectura = crear('div', 'pd-lectura');
      lectura.append(crear('span', 'pd-valor', numero(v.actual, v.decimales)), crear('span', 'pd-unidad', v.unidad));
      titulo.append(lectura);
    }
    cabecera.append(titulo, pill(v.estado));
    caja.append(cabecera);
    if (v.datos.length) {
      const datos = crear('div', 'pd-datos');
      v.datos.forEach(d => datos.append(crear('span', d.alerta ? 'pd-chip alerta' : 'pd-chip', d.texto)));
      caja.append(datos);
    }
    caja.append(grafico(v));
    return caja;
  }

  function pasoBonito(rango) {
    const bruto = rango / 4;
    const potencia = Math.pow(10, Math.floor(Math.log10(bruto)));
    const n = bruto / potencia;
    return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * potencia;
  }

  function segmentos(puntos) {
    const salida = [];
    let actual = [];
    puntos.forEach((p, i) => {
      if (i && p.t - puntos[i - 1].t > 2 * HORA_MS) { salida.push(actual); actual = []; }
      actual.push(p);
    });
    if (actual.length) salida.push(actual);
    return salida;
  }

  function tramosConDatos(tiempos, tFinal) {
    const salida = [];
    tiempos.forEach(t => {
      const ultimo = salida[salida.length - 1];
      if (ultimo && t - ultimo.fin <= HUECO_MS) ultimo.fin = Math.max(ultimo.fin, t);
      else salida.push({ ini: t, fin: t });
    });
    salida[salida.length - 1].fin = Math.max(salida[salida.length - 1].fin, tFinal);
    salida.forEach(s => { s.fin = Math.max(s.fin, s.ini + HORA_MS); });
    return salida;
  }

  function textoHueco(ms) {
    const dias = Math.round(ms / DIA_MS);
    if (dias >= 1) return `${dias} día${dias === 1 ? '' : 's'} sin datos`;
    return `${Math.round(ms / HORA_MS)} h sin datos`;
  }

  function pasoHoras(pxPorHora) {
    return [1, 3, 6, 12, 24, 48].find(h => h * pxPorHora >= SEPARACION_ETIQUETAS) || 48;
  }

  function grafico(v) {
    const cont = crear('div', 'pd-graf');
    const serie = v.serie.map(p => ({ ...p, t: p.t * 1000 }));
    if (serie.length < 2) {
      cont.append(crear('div', 'pd-vacio', 'Aún no hay suficientes datos para graficar.'));
      return cont;
    }

    const tUltimo = serie[serie.length - 1].t;
    let proyeccion = null;
    if (v.proyeccion.length === 2) {
      const [a, b] = v.proyeccion.map(p => ({ t: p.t * 1000, v: p.v }));
      const tFin = Math.min(b.t, tUltimo + MAX_PROYECCION_MS);
      const vFin = a.v + (b.v - a.v) * (tFin - a.t) / (b.t - a.t);
      proyeccion = { a, b: { t: tFin, v: vFin }, cruza: b.t <= tFin, dias: v.dias_al_limite };
    }
    const tendencia = (v.linea_tendencia || []).map(p => ({ t: p.t * 1000, v: p.v }));
    const pronostico = (v.pronostico || []).map(p => ({ ...p, t: p.t * 1000, futuro: true }));
    const tMax = Math.max(proyeccion ? proyeccion.b.t : tUltimo, pronostico.length ? pronostico[pronostico.length - 1].t : tUltimo);

    const valores = [...serie, ...pronostico, ...tendencia].flatMap(p => [p.v, p.bajo, p.alto]).filter(x => x !== undefined);
    if (proyeccion) valores.push(proyeccion.a.v, proyeccion.b.v);
    let yMin = Math.min(...valores);
    let yMax = Math.max(...valores);
    const rangoDatos = Math.max(yMax - yMin, 1e-6);
    const mostrarLimite = !!proyeccion || (v.limite > yMin - rangoDatos && v.limite < yMax + rangoDatos);
    if (mostrarLimite) { yMin = Math.min(yMin, v.limite); yMax = Math.max(yMax, v.limite); }
    const margen = (yMax - yMin || 1) * 0.08;
    yMin -= margen;
    yMax += margen;

    const ancho = ANCHO - M.izq - M.der;
    const alto = ALTO - M.arr - M.aba;
    const tiempos = [...new Set([...serie, ...pronostico].map(p => p.t))].sort((a, b) => a - b);
    const tramos = tramosConDatos(tiempos, tMax);
    const anchoHueco = tramos.length > 1 ? Math.min(ANCHO_HUECO, ancho * 0.25 / (tramos.length - 1)) : 0;
    const totalMs = tramos.reduce((suma, s) => suma + s.fin - s.ini, 0);
    const escala = (ancho - anchoHueco * (tramos.length - 1)) / totalMs;
    let acumulado = M.izq;
    tramos.forEach(s => { s.x = acumulado; acumulado += (s.fin - s.ini) * escala + anchoHueco; });
    const tramoDe = t => tramos.find(s => t <= s.fin) || tramos[tramos.length - 1];
    const x = t => {
      const s = tramoDe(t);
      return s.x + (Math.min(Math.max(t, s.ini), s.fin) - s.ini) * escala;
    };
    const y = val => M.arr + (yMax - val) / (yMax - yMin) * alto;

    const lienzo = svg('svg', { viewBox: `0 0 ${ANCHO} ${ALTO}`, class: 'pd-svg', role: 'img',
      'aria-label': `${v.etiqueta}: ${v.mensaje}` });

    const paso = pasoBonito(yMax - yMin);
    const decimalesEje = paso < 1 ? Math.min(3, Math.ceil(-Math.log10(paso))) : 0;
    for (let val = Math.ceil(yMin / paso) * paso; val <= yMax; val += paso) {
      svg('line', { x1: M.izq, x2: ANCHO - M.der, y1: y(val), y2: y(val), class: 'pd-grid' }, lienzo);
      svg('text', { x: M.izq - 6, y: y(val) + 3.5, class: 'pd-eje', 'text-anchor': 'end' }, lienzo)
        .textContent = numero(val, decimalesEje);
    }

    const horas = pasoHoras(escala * HORA_MS);
    const dia = fecha => fecha.toLocaleDateString('es-CL', { day: '2-digit', month: '2-digit' });
    const hora = fecha => `${String(fecha.getHours()).padStart(2, '0')}:00`;
    let bordeEtiqueta = -Infinity;
    const etiqueta = (px, texto, ancla, clase) => {
      const largo = texto.length * 6.8;
      const izquierda = ancla === 'start' ? px : px - largo / 2;
      if (izquierda < bordeEtiqueta + 8 || izquierda + largo > ANCHO - 2) return;
      bordeEtiqueta = izquierda + largo;
      svg('text', { x: px, y: ALTO - 9, class: clase, 'text-anchor': ancla }, lienzo).textContent = texto;
    };
    tramos.forEach(s => {
      const inicio = new Date(s.ini);
      etiqueta(s.x, inicio.getHours() ? `${dia(inicio)} ${hora(inicio)}` : dia(inicio), 'start', 'pd-eje pd-eje-dia');
      const marca = new Date(s.ini);
      marca.setMinutes(0, 0, 0);
      if (marca.getTime() < s.ini) marca.setHours(marca.getHours() + 1);
      while (marca.getHours() % Math.min(horas, 24)) marca.setHours(marca.getHours() + 1);
      for (; marca.getTime() <= s.fin; marca.setHours(marca.getHours() + horas)) {
        const px = x(marca.getTime());
        const medianoche = marca.getHours() === 0;
        svg('line', { x1: px, x2: px, y1: M.arr, y2: ALTO - M.aba, class: medianoche ? 'pd-grid pd-grid-dia' : 'pd-grid' }, lienzo);
        etiqueta(px, medianoche ? dia(marca) : hora(marca), 'middle', medianoche ? 'pd-eje pd-eje-dia' : 'pd-eje');
      }
    });

    if (tramos.length > 1) {
      const id = `pdRayas${++graficos}`;
      const patron = svg('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' },
        svg('defs', {}, lienzo));
      svg('line', { x1: 0, y1: 0, x2: 0, y2: 6, class: 'pd-rayas' }, patron);
      tramos.slice(1).forEach((s, i) => {
        const previo = tramos[i];
        const xHueco = s.x - anchoHueco;
        svg('rect', { x: xHueco, y: M.arr, width: anchoHueco, height: alto, fill: `url(#${id})`, class: 'pd-hueco' }, lienzo);
        if (anchoHueco >= 16) {
          const cx = xHueco + anchoHueco / 2 + 4;
          const cy = M.arr + alto / 2;
          svg('text', { x: cx, y: cy, class: 'pd-eje pd-eje-hueco', 'text-anchor': 'middle', transform: `rotate(-90 ${cx} ${cy})` }, lienzo)
            .textContent = textoHueco(s.ini - previo.fin);
        }
      });
    }

    segmentos(serie.filter(p => p.bajo !== undefined)).forEach(tramo => {
      const arriba = tramo.map(p => `${x(p.t)},${y(p.alto)}`);
      const abajo = tramo.slice().reverse().map(p => `${x(p.t)},${y(p.bajo)}`);
      svg('polygon', { points: [...arriba, ...abajo].join(' '), class: 'pd-banda' }, lienzo);
    });

    if (pronostico.length) {
      const arriba = pronostico.map(p => `${x(p.t)},${y(p.alto)}`);
      const abajo = pronostico.slice().reverse().map(p => `${x(p.t)},${y(p.bajo)}`);
      svg('polygon', { points: [...arriba, ...abajo].join(' '), class: 'pd-banda-futura' }, lienzo);
      const xAhora = x(pronostico[0].t);
      svg('line', { x1: xAhora, x2: xAhora, y1: M.arr, y2: ALTO - M.aba, class: 'pd-ahora' }, lienzo);
      svg('text', { x: xAhora + 4, y: M.arr + 9, class: 'pd-eje pd-eje-ahora', 'text-anchor': 'start' }, lienzo)
        .textContent = 'ahora';
    }

    if (mostrarLimite) {
      svg('line', { x1: M.izq, x2: ANCHO - M.der, y1: y(v.limite), y2: y(v.limite), class: 'pd-limite' }, lienzo);
      svg('text', { x: M.izq + 6, y: y(v.limite) + (v.sentido < 0 ? 13 : -5), class: 'pd-eje pd-eje-limite', 'text-anchor': 'start' }, lienzo)
        .textContent = `Límite ${numero(v.limite, Number.isInteger(v.limite) ? 0 : 1)} ${v.unidad}`;
    }

    segmentos(serie).forEach(tramo => {
      svg('polyline', { points: tramo.map(p => `${x(p.t)},${y(p.v)}`).join(' '), class: 'pd-linea' }, lienzo);
    });

    if (tendencia.length === 2) {
      const [a, b] = tendencia;
      const valor = t => a.v + (b.v - a.v) * (t - a.t) / (b.t - a.t);
      tramos.forEach(s => {
        const desde = Math.max(a.t, s.ini);
        const hasta = Math.min(b.t, s.fin);
        if (desde < hasta) {
          svg('line', { x1: x(desde), y1: y(valor(desde)), x2: x(hasta), y2: y(valor(hasta)), class: 'pd-tend' }, lienzo);
        }
      });
    }

    if (proyeccion) {
      svg('line', { x1: x(proyeccion.a.t), y1: y(proyeccion.a.v), x2: x(proyeccion.b.t), y2: y(proyeccion.b.v), class: 'pd-proy' }, lienzo);
      if (proyeccion.cruza) {
        svg('circle', { cx: x(proyeccion.b.t), cy: y(proyeccion.b.v), r: 4.5, class: 'pd-proy-punto' }, lienzo);
        const dias = Math.max(1, Math.round(proyeccion.dias));
        svg('text', { x: x(proyeccion.b.t) - 7, y: y(proyeccion.b.v) + (v.sentido < 0 ? -9 : 16), class: 'pd-eje pd-eje-proy', 'text-anchor': 'end' }, lienzo)
          .textContent = `~${dias} día${dias === 1 ? '' : 's'}`;
      }
    }

    const ultimo = serie[serie.length - 1];
    svg('circle', { cx: x(ultimo.t), cy: y(ultimo.v), r: 4, class: 'pd-punto' }, lienzo);

    const cruz = svg('line', { y1: M.arr, y2: ALTO - M.aba, class: 'pd-cruz' }, lienzo);
    const marca = svg('circle', { r: 4.5, class: 'pd-punto pd-marca' }, lienzo);
    const zona = svg('rect', { x: M.izq, y: M.arr, width: ancho, height: alto, class: 'pd-zona-hover' }, lienzo);
    const tooltip = crear('div', 'pd-tooltip');
    const puntosHover = [...serie, ...pronostico.filter(p => p.t > tUltimo)].map(p => ({ ...p, px: x(p.t) }));

    zona.addEventListener('pointermove', ev => {
      const caja = lienzo.getBoundingClientRect();
      const pxCursor = (ev.clientX - caja.left) / caja.width * ANCHO;
      const p = puntosHover.reduce((mejor, q) => (Math.abs(q.px - pxCursor) < Math.abs(mejor.px - pxCursor) ? q : mejor));
      cruz.setAttribute('x1', p.px);
      cruz.setAttribute('x2', p.px);
      marca.setAttribute('cx', p.px);
      marca.setAttribute('cy', y(p.futuro ? (p.bajo + p.alto) / 2 : p.v));
      cont.classList.add('hover');

      const fecha = new Date(p.t);
      tooltip.innerHTML = '';
      tooltip.append(crear('div', 'pd-tt-fecha', `${fecha.toLocaleDateString('es-CL', { day: '2-digit', month: '2-digit' })} ${fecha.toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}`));
      if (p.futuro) {
        tooltip.append(crear('div', 'pd-tt-valor', `Esperado: ${numero(p.bajo, v.decimales)} a ${numero(p.alto, v.decimales)} ${v.unidad}`));
      } else {
        tooltip.append(crear('div', 'pd-tt-valor', `${numero(p.v, Math.max(v.decimales, 1))} ${v.unidad}`));
      }
      if (!p.futuro && p.bajo !== undefined) {
        tooltip.append(crear('div', 'pd-tt-normal', `Normal: ${numero(p.bajo, v.decimales)} a ${numero(p.alto, v.decimales)} ${v.unidad}`));
      }
      const izquierda = p.px / ANCHO * 100;
      tooltip.style.left = `${izquierda}%`;
      tooltip.style.transform = izquierda > 60 ? 'translateX(calc(-100% - 12px))' : 'translateX(12px)';
    });
    zona.addEventListener('pointerleave', () => cont.classList.remove('hover'));

    cont.append(lienzo, tooltip, leyenda(serie.some(p => p.bajo !== undefined), mostrarLimite, !!proyeccion, pronostico.length > 0, tendencia.length === 2));
    return cont;
  }

  function leyenda(banda, limite, proyeccion, futuro, tendencia) {
    const fila = crear('div', 'pd-leyenda');
    const item = (clase, texto) => {
      const el = crear('span', 'pd-ley-item');
      el.append(crear('span', `pd-ley-sw ${clase}`), crear('span', '', texto));
      fila.append(el);
    };
    item('linea', 'Promedio por hora');
    if (banda) item('banda', 'Rango normal');
    if (futuro) item('futura', 'Esperado próximas 24 h');
    if (tendencia) item('tend', 'Tendencia');
    if (limite) item('limite', 'Límite');
    if (proyeccion) item('proy', 'Proyección');
    return fila;
  }

  window.predictivoResumen = nodos => {
    resumen = nodos;
    if (selId && !resumen.some(n => n.node_id === selId)) { selId = null; detalle = null; }
    renderLista();
    if (visible()) {
      if (selId) pedirDetalle(); else renderDetalle(false);
    }
  };

  window.predictivoDetalle = d => {
    if (d && d.node_id !== selId) return;
    detalle = d;
    renderDetalle(false);
  };

  window.predictivoMostrar = () => {
    if (!selId && resumen.length) {
      seleccionar(ordenados()[0].node_id);
      return;
    }
    renderLista();
    if (selId) pedirDetalle(); else renderDetalle(false);
  };
})();
