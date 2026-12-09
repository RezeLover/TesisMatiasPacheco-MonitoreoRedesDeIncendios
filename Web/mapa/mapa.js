(() => {
  'use strict';

  const PLANO_W = 1630;
  const PLANO_H = 540;
  const PROPORCION = PLANO_W / PLANO_H;

  const ANCHO_DEF = 0.030;
  const ANCHO_MIN = 0.018;
  const ALTO_DEF  = ANCHO_DEF * PROPORCION;

  const ICONO_DETECTOR = `
    <svg class="zona-icono" viewBox="0 0 100 100" aria-hidden="true">
      <rect x="2" y="2" width="96" height="96" fill="#e31e24"/>
      <rect x="7" y="7" width="86" height="86" fill="none" stroke="#fff" stroke-width="2.5"/>
      <rect x="20" y="20" width="60" height="6" rx="2" fill="#fff"/>
      <path d="M29 26H71C71 42 61 49 50 49C39 49 29 42 29 26Z" fill="#fff"/>
      <circle cx="50" cy="37" r="4" fill="#e31e24"/>
      <g fill="none" stroke="#fff" stroke-width="4.5" stroke-linecap="round">
        <path d="M36 84C30 77 42 71 36 63"/>
        <path d="M50 86C44 79 56 73 50 64"/>
        <path d="M64 84C58 77 70 71 64 63"/>
      </g>
    </svg>`;

  const iconoPng = archivo => `<img class="zona-icono" src="/mapa/${archivo}" alt="" draggable="false">`;

  const PISOS = [
    { num: 1, plano: 'plano-cimubb-piso1.png?v=1' },
  ];

  const TIPOS = [
    { id: 'red_humeda', nombre: 'Red húmeda',       icono: iconoPng('icono-red-humeda.png') },
    { id: 'extintor',   nombre: 'Extintor',         icono: iconoPng('icono-extintor.png') },
    { id: 'detector',   nombre: 'Detector de humo', icono: ICONO_DETECTOR },
  ];

  const ESTADOS = {
    ok:      'Normal',
    warn:    'Advertencia',
    crit:    'Crítico',
    offline: 'Sin datos',
    vacia:   'Sin asociar',
  };

  const LECTURAS = [
    { campo: 'temperatura', etiqueta: 'T',    unidad: '°C',  alerta: 'TEMP' },
    { campo: 'humedad',     etiqueta: 'HR',   unidad: '%',   alerta: 'HUMEDAD' },
    { campo: 'presion_bar', etiqueta: 'P',    unidad: 'bar', alerta: 'PRESION' },
    { campo: 'humo_ppm',    etiqueta: 'Humo', unidad: 'ppm', alerta: 'HUMO' },
  ];

  const els = new Map();

  let zonas      = [];
  let piso       = PISOS[0].num;
  let selId      = null;
  let editando   = false;
  let firmaNodos = null;

  const ESTADOS_REVISION = { ok: 'OK', observacion: 'Con observación', falla: 'Falla' };
  const DIA_MS = 86400000;

  let revisiones = {};
  let diasLimite = 30;

  let nombresPendientes = {};
  let timerNombres = null;
  let timerAviso   = null;

  let escala = 1, panX = 0, panY = 0;
  let ajustePendiente = true;
  let drag  = null;
  let ghost = null;

  let viewport, canvas, plano, contZonas, contPisos, side, hint;

  const clamp = (v, min, max) => (v < min ? min : v > max ? max : v);
  const altoDe = ancho => ancho * PROPORCION;
  const nuevoId = () => 'z' + Date.now().toString(36) + Math.floor(Math.random() * 1e4).toString(36);
  const tipoDe = id => TIPOS.find(t => t.id === id) || TIPOS[0];
  const zonaPorId = id => zonas.find(z => z.id === id);
  const pisoValido = num => (PISOS.some(p => p.num === num) ? num : PISOS[0].num);

  function ubicar(el, x, y, w, h) {
    el.style.left   = `${x * 100}%`;
    el.style.top    = `${y * 100}%`;
    el.style.width  = `${w * 100}%`;
    el.style.height = `${h * 100}%`;
  }

  function sanear(z) {
    const w = clamp(Number(z.w) || ANCHO_DEF, ANCHO_MIN, 1 / PROPORCION);
    const h = altoDe(w);
    const hRecibido = Number(z.h) || h;
    return {
      id:       z.id || nuevoId(),
      nombre:   String(z.nombre || 'Zona sin nombre'),
      tipo:     tipoDe(z.tipo).id,
      x:        clamp(Number(z.x) || 0, 0, 1 - w),
      y:        clamp((Number(z.y) || 0) + (hRecibido - h) / 2, 0, 1 - h),
      w,
      h,
      piso:     pisoValido(Number(z.piso)),
      node_ids: Array.isArray(z.node_ids) ? z.node_ids.map(String) : [],
    };
  }

  function escribiendoEnPanel() {
    const activo = document.activeElement;
    return side.contains(activo) && ['INPUT', 'SELECT', 'TEXTAREA'].includes(activo.tagName);
  }

  function aviso(texto) {
    hint.textContent = texto;
    clearTimeout(timerAviso);
    timerAviso = setTimeout(() => { hint.textContent = ''; }, 2600);
  }

  function enviar(obj) {
    if (!enviarComando(obj)) aviso('Sin conexión con el servidor: el cambio no se guardó');
  }

  function guardar(z) {
    if (z) enviar({ cmd: 'guardar_zona', zona: z });
  }

  function modificarZona(id, cambio) {
    const z = zonaPorId(id);
    if (!z) return;
    cambio(z);
    guardar(z);
    pintarEstados();
  }

  function cambiarNombre(id, nombre) {
    const z = zonaPorId(id);
    if (z) z.nombre = nombre;
    nombresPendientes[id] = nombre;
    clearTimeout(timerNombres);
    timerNombres = setTimeout(enviarNombres, 500);
  }

  function enviarNombres() {
    clearTimeout(timerNombres);
    Object.entries(nombresPendientes).forEach(([id, nombre]) => {
      const z = zonaPorId(id);
      if (z) { z.nombre = nombre; guardar(z); }
    });
    nombresPendientes = {};
  }

  function recibirZonas(lista) {
    zonas = lista.map(sanear);
    Object.entries(nombresPendientes).forEach(([id, nombre]) => {
      const z = zonaPorId(id);
      if (z) z.nombre = nombre;
    });
    if (selId && !zonaPorId(selId)) selId = null;

    renderZonas();
    if (!escribiendoEnPanel()) renderPanel();
  }

  function nivelDeNodo(id) {
    const n = nodos.get(id);
    if (!n) return 'offline';
    if (criticoSinDatos(n)) return 'crit';
    if (!n.online) return 'offline';
    return n.nivel || 'ok';
  }

  function estadoRevision(z) {
    const r = revisiones[z.id];
    if (!r) return { vencida: true, texto: 'Sin inspecciones registradas' };
    const dias = Math.floor((Date.now() - new Date(r.fecha).getTime()) / DIA_MS);
    const hace = dias === 0 ? 'hoy' : `hace ${dias} día${dias === 1 ? '' : 's'}`;
    return { vencida: dias > diasLimite, texto: `Última: ${hace} · ${r.inspector} · ${ESTADOS_REVISION[r.estado] || r.estado}` };
  }

  function nivelDeZona(z) {
    if (!z.node_ids.length) return 'vacia';
    const niveles = z.node_ids.map(nivelDeNodo);
    return ['crit', 'warn', 'offline'].find(n => niveles.includes(n)) || 'ok';
  }

  function aplicarTransform() {
    canvas.style.transform = `translate(${panX}px, ${panY}px) scale(${escala})`;
  }

  function ajustar() {
    const r = viewport.getBoundingClientRect();
    if (!r.width || !r.height) return;
    escala = Math.min(r.width / PLANO_W, r.height / PLANO_H) * 0.95;
    panX = (r.width  - PLANO_W * escala) / 2;
    panY = (r.height - PLANO_H * escala) / 2;
    aplicarTransform();
  }

  function zoomEn(nueva, cx, cy) {
    nueva = clamp(nueva, 0.15, 8);
    const k = nueva / escala;
    panX = cx - k * (cx - panX);
    panY = cy - k * (cy - panY);
    escala = nueva;
    aplicarTransform();
  }

  function fracDe(ev) {
    const r = canvas.getBoundingClientRect();
    return {
      x: clamp((ev.clientX - r.left) / r.width,  0, 1),
      y: clamp((ev.clientY - r.top)  / r.height, 0, 1),
    };
  }

  function renderZonas() {
    contZonas.innerHTML = '';
    els.clear();
    zonas.filter(z => z.piso === piso).forEach(z => {
      const el = crear('div', 'zona');
      el.dataset.id = z.id;
      el.append(crear('span', 'zona-ico'), crear('span', 'zona-tag'), crear('span', 'zona-handle'));
      contZonas.append(el);
      els.set(z.id, el);
      ubicar(el, z.x, z.y, z.w, z.h);
    });
    pintarEstados();
  }

  function pintarPisos() {
    contPisos.querySelectorAll('.mp-piso').forEach(boton => {
      const num = Number(boton.dataset.piso);
      const niveles = zonas.filter(z => z.piso === num).map(nivelDeZona);
      const alerta = ['crit', 'warn'].find(n => niveles.includes(n));
      boton.className = `mp-btn mp-piso${alerta ? ' ' + alerta : ''}${num === piso ? ' on' : ''}`;
    });
  }

  function cambiarPiso(num) {
    if (num === piso) return;
    enviarNombres();
    piso = num;
    selId = null;
    plano.src = `/mapa/${PISOS.find(p => p.num === num).plano}`;
    renderZonas();
    renderPanel();
  }

  function pintarEstados() {
    zonas.forEach(z => {
      const el = els.get(z.id);
      if (!el) return;

      const nivel = nivelDeZona(z);
      const revision = estadoRevision(z);
      el.className = `zona ${nivel}${z.id === selId ? ' sel' : ''}${revision.vencida ? ' vencida' : ''}`;
      const ico = el.querySelector('.zona-ico');
      if (ico.dataset.tipo !== z.tipo) {
        ico.innerHTML = tipoDe(z.tipo).icono;
        ico.dataset.tipo = z.tipo;
      }
      el.querySelector('.zona-tag').textContent = z.nombre;
      el.title = `${z.nombre}  ·  ${ESTADOS[nivel].toUpperCase()}  ·  ` +
                 (z.node_ids.length ? z.node_ids.join(', ') : 'sin nodos asociados') +
                 (revision.vencida ? `  ·  REVISIÓN VENCIDA` : '');
    });

    const hayCriticas = zonas.some(z => nivelDeZona(z) === 'crit');
    const mapaVisible = document.getElementById('viewMapa').classList.contains('visible');
    document.getElementById('tabMapa').classList.toggle('hot', hayCriticas && !mapaVisible);

    pintarPisos();
    refrescarVivo();

    const firma = [...configNodos.keys()].sort().join('|');
    if (firma !== firmaNodos) { firmaNodos = firma; renderPanel(); }
  }

  function seccion(titulo, ...contenido) {
    const caja = crear('div', 'ms-box');
    caja.append(...contenido);
    side.append(crear('div', 'ms-title', titulo), caja);
  }

  function campo(etiqueta, control) {
    const el = crear('div', 'ms-field');
    el.append(crear('div', 'ms-label', etiqueta), control);
    return el;
  }

  function renderPanel() {
    side.innerHTML = '';
    const z = selId && zonaPorId(selId);
    if (z) renderPanelZona(z);
    else renderLeyenda();
    pintarEstados();
  }

  function renderPanelZona(z) {
    const nombre = crear('input');
    nombre.type = 'text';
    nombre.value = z.nombre;
    nombre.disabled = !editando;
    nombre.addEventListener('input', () => { cambiarNombre(z.id, nombre.value); pintarEstados(); });
    nombre.addEventListener('change', enviarNombres);

    const tipo = crear('select');
    tipo.disabled = !editando;
    TIPOS.forEach(t => tipo.add(new Option(t.nombre, t.id, false, t.id === z.tipo)));
    tipo.addEventListener('change', () => modificarZona(z.id, actual => { actual.tipo = tipo.value; }));

    const estado = crear('div', 'ms-estado');
    estado.id = 'msEstado';

    seccion('Zona seleccionada', campo('Nombre', nombre), campo('Tipo de recurso', tipo));
    seccion('Nodos asociados', listaNodos(z));
    seccion('Estado en vivo', estado);
    seccion('Inspecciones', cajaInspecciones(z));

    if (editando) {
      const borrar = crear('button', 'ms-del', 'ELIMINAR ZONA');
      borrar.addEventListener('click', () => eliminarZona(z.id));
      side.append(borrar);
    } else {
      side.append(crear('div', 'ms-nota', 'Activa MODO EDICIÓN para modificar.'));
    }
  }

  function cajaInspecciones(z) {
    const caja = crear('div', 'ms-insp');
    const revision = estadoRevision(z);
    caja.append(crear('div', revision.vencida ? 'ms-insp-estado vencida' : 'ms-insp-estado',
      revision.vencida ? `Inspección vencida · ${revision.texto}` : revision.texto));

    const lista = crear('div', 'ms-insp-lista');
    lista.id = 'msHistorial';
    const pedido = enviarComando({ cmd: 'obtener_revisiones', zona_id: z.id });
    lista.append(crear('div', 'ms-empty', pedido ? 'Cargando historial…' : 'Sin conexión con el servidor.'));

    const qr = crear('button', 'ms-qr solo-admin', 'IMPRIMIR QR');
    qr.addEventListener('click', () => imprimirQR(z));
    caja.append(lista, qr);
    return caja;
  }

  function filaRevision(r) {
    const fecha = new Date(r.fecha);
    const fila = crear('div', `ms-insp-item ${r.estado}`);
    const cabecera = crear('div', 'ms-insp-cab');
    cabecera.append(
      crear('b', '', ESTADOS_REVISION[r.estado] || r.estado),
      crear('span', '', `${fecha.toLocaleDateString('es-CL')} ${fecha.toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}`),
    );
    fila.append(cabecera, crear('div', 'ms-insp-quien', r.inspector));

    const pendientes = r.checklist.filter(c => !c.ok).map(c => c.texto);
    if (pendientes.length) fila.append(crear('div', 'ms-insp-malos', `No cumple: ${pendientes.join(' · ')}`));
    if (r.comentario) fila.append(crear('div', 'ms-insp-com', r.comentario));

    const foto = crear('button', 'ms-insp-foto', 'VER FOTO');
    foto.addEventListener('click', () => enviarComando({ cmd: 'obtener_foto', id: r.id }));
    fila.append(foto);
    return fila;
  }

  function imprimirQR(z) {
    if (!location.hostname || ['localhost', '127.0.0.1'].includes(location.hostname)) {
      aviso('Para imprimir el QR abre el dashboard con la IP del servidor, no con localhost');
      return;
    }
    const url = `${location.origin}/inspeccion/?z=${encodeURIComponent(z.id)}`;
    const qr = qrcode(0, 'M');
    qr.addData(url);
    qr.make();

    const ventana = window.open('', '_blank', 'width=420,height=620');
    if (!ventana) { aviso('El navegador bloqueó la ventana de impresión'); return; }
    const icono = tipoDe(z.tipo).icono.replace(/src="\/mapa\//g, `src="${location.origin}/mapa/`);
    ventana.document.write(`<!doctype html><html lang="es"><head><meta charset="utf-8">
      <title>QR · ${escapar(z.nombre)}</title>
      <style>
        body { margin: 0; font-family: system-ui, sans-serif; display: flex; justify-content: center; padding: 24px; }
        .etiqueta { width: 300px; border: 2px solid #222; border-radius: 10px; padding: 18px; text-align: center; }
        .ico svg, .ico img { width: 56px; height: 56px; }
        h1 { font-size: 18px; margin: 8px 0 2px; }
        p { margin: 0; color: #444; font-size: 13px; }
        svg.qr, .qr svg { width: 240px; height: 240px; margin: 12px auto; display: block; }
        .pie { font-weight: 600; color: #111; }
      </style></head><body><div class="etiqueta">
        <div class="ico">${icono}</div>
        <h1>${escapar(z.nombre)}</h1>
        <p>${escapar(tipoDe(z.tipo).nombre)} · Piso ${z.piso}</p>
        <div class="qr">${qr.createSvgTag({ cellSize: 6, margin: 2, scalable: true })}</div>
        <p class="pie">Escanea para registrar la inspección</p>
      </div></body></html>`);
    ventana.document.close();
    setTimeout(() => ventana.print(), 600);
  }

  function listaNodos(z) {
    const lista = crear('div', 'ms-nodos');
    const ids = [...new Set([...configNodos.keys(), ...nodos.keys(), ...z.node_ids])].sort();

    if (!ids.length) {
      lista.append(crear('div', 'ms-empty', 'No hay nodos registrados todavía. Créalos en PANEL → GESTIONAR NODOS.'));
      return lista;
    }

    ids.forEach(id => {
      const chk = crear('input');
      chk.type = 'checkbox';
      chk.checked = z.node_ids.includes(id);
      chk.disabled = !editando;
      chk.addEventListener('change', () => modificarZona(z.id, actual => {
        actual.node_ids = actual.node_ids.filter(n => n !== id);
        if (chk.checked) actual.node_ids.push(id);
      }));

      const txt = crear('div', 'ms-nodo-txt');
      txt.append(
        crear('b', '', configNodos.get(id)?.zona || nodos.get(id)?.zona || id),
        crear('span', 'ms-nodo-id', id),
      );

      const fila = crear('label', 'ms-nodo');
      fila.append(chk, txt);
      lista.append(fila);
    });
    return lista;
  }

  function renderLeyenda() {
    const estados = crear('div', 'ms-leyenda');
    Object.entries(ESTADOS).forEach(([clave, texto]) => {
      const fila = crear('div', 'ms-ley-row');
      fila.append(crear('div', `ms-sw ${clave}`), crear('div', 'ms-ley-txt', texto));
      estados.append(fila);
    });
    const vencida = crear('div', 'ms-ley-row');
    vencida.append(crear('div', 'ms-sw-vencida', '!'), crear('div', 'ms-ley-txt', `Inspección vencida (más de ${diasLimite} días)`));
    estados.append(vencida);

    const tipos = crear('div', 'ms-tipos');
    TIPOS.forEach(t => {
      const ico = crear('span', 'ms-tipo-ico');
      ico.innerHTML = t.icono;
      const fila = crear('div', 'ms-tipo-row');
      fila.append(ico, crear('span', '', t.nombre));
      tipos.append(fila);
    });

    seccion('Simbología', estados);
    seccion('Tipos de recurso', tipos);
  }

  function valor(etiqueta, dato, alerta) {
    const el = crear('span', alerta ? 'ms-val hot' : 'ms-val', `${etiqueta} `);
    el.append(crear('b', '', dato));
    return el;
  }

  function refrescarVivo() {
    const box = document.getElementById('msEstado');
    const z = selId && zonaPorId(selId);
    if (!box || !z) return;

    box.innerHTML = '';
    const nivel = nivelDeZona(z);
    box.append(crear('span', `ms-badge ${nivel}`, ESTADOS[nivel].toUpperCase()));

    if (!z.node_ids.length) {
      box.append(crear('div', 'ms-empty', 'Esta zona no tiene nodos asociados, por lo que no reporta estado.'));
      return;
    }

    const lecturas = crear('div', 'ms-lect');
    z.node_ids.forEach(id => {
      lecturas.append(crear('div', 'ms-lect-nodo', `${id}  ·  ${ESTADOS[nivelDeNodo(id)].toUpperCase()}`));
      lecturas.append(crear('div', 'ms-lect-hora', textoUltimaLectura(nodos.get(id))));

      const p = nodos.get(id)?.latest;
      if (!p) {
        lecturas.append(crear('div', 'ms-val', configNodos.has(id) ? 'Registrado, sin lecturas aún.' : 'Nodo desconocido.'));
        return;
      }

      const alertas = p.alertas || [];
      const vals = crear('div', 'ms-lect-vals');
      LECTURAS.forEach(l => {
        if (p[l.campo] != null) {
          vals.append(valor(l.etiqueta, p[l.campo] + l.unidad, alertas.some(a => a.startsWith(l.alerta))));
        }
      });
      if (p.detector_activo != null) vals.append(valor('Det.', p.detector_activo ? 'OK' : 'FALLA', !p.detector_activo));
      if (p.fuga_detectada  != null) vals.append(valor('Fuga', p.fuga_detectada  ? 'SÍ' : 'NO',    p.fuga_detectada));
      if (p.gabinete_abierto != null) vals.append(valor('Gabinete', p.gabinete_abierto ? 'ABIERTO' : 'CERRADO', p.gabinete_abierto));
      if (p.llama_detectada  != null) vals.append(valor('Llama', p.llama_detectada ? 'SÍ' : 'NO', p.llama_detectada));
      if (p.acceso_obstruido != null) vals.append(valor('Acceso', p.acceso_obstruido ? 'OBSTRUIDO' : 'LIBRE', p.acceso_obstruido));
      if (p.extintor_presente != null) vals.append(valor('Extintor', p.extintor_presente ? 'EN SU LUGAR' : 'RETIRADO', !p.extintor_presente));
      lecturas.append(vals);

      if (alertas.length) lecturas.append(crear('div', 'ms-alertas', alertas.join('  ·  ')));
    });
    box.append(lecturas);
  }

  function seleccionar(id) {
    if (selId === id) return;
    enviarNombres();
    selId = id;
    renderPanel();
  }

  function crearZona(x, y, w) {
    const z = sanear({ id: nuevoId(), nombre: `Zona ${zonas.length + 1}`, tipo: TIPOS[0].id, x, y, w, piso, node_ids: [] });
    zonas.push(z);
    guardar(z);
    renderZonas();
    seleccionar(z.id);
    const input = side.querySelector('input[type="text"]');
    if (input && !input.disabled) { input.focus(); input.select(); }
  }

  async function eliminarZona(id) {
    const z = zonaPorId(id);
    if (!z || !await confirmar(`¿Eliminar «${z.nombre}» del plano?`, '', 'Eliminar')) return;
    zonas = zonas.filter(o => o.id !== id);
    if (selId === id) selId = null;
    enviar({ cmd: 'eliminar_zona', id });
    renderZonas();
    renderPanel();
  }

  function ladoArrastre(d, p) {
    return Math.max(Math.abs(p.x - d.fx), Math.abs(p.y - d.fy) / PROPORCION);
  }

  function iniciarPan(ev) {
    drag = { modo: 'pan', px: ev.clientX, py: ev.clientY, panX, panY, movido: false };
    viewport.classList.add('arrastrando');
  }

  function onDown(ev) {
    ev.preventDefault();
    if (ev.button === 1 || ev.button === 2 || ev.ctrlKey) { iniciarPan(ev); return; }

    const p = fracDe(ev);
    const el = ev.target.closest('.zona');
    const z = el && zonaPorId(el.dataset.id);

    if (z) {
      seleccionar(z.id);
      if (editando) {
        const modo = ev.target.closest('.zona-handle') ? 'resize' : 'mover';
        drag = { modo, id: z.id, fx: p.x, fy: p.y, orig: { x: z.x, y: z.y, w: z.w }, movido: false };
      }
    } else if (editando) {
      drag = { modo: 'crear', fx: p.x, fy: p.y, movido: false };
      ghost = crear('div', 'zona-ghost');
      contZonas.append(ghost);
    } else {
      iniciarPan(ev);
    }
  }

  function onMove(ev) {
    if (!drag) return;
    drag.movido = true;

    if (drag.modo === 'pan') {
      panX = drag.panX + ev.clientX - drag.px;
      panY = drag.panY + ev.clientY - drag.py;
      aplicarTransform();
      return;
    }

    const p = fracDe(ev);

    if (drag.modo === 'crear') {
      const lado = ladoArrastre(drag, p);
      ubicar(ghost, Math.min(drag.fx, p.x), Math.min(drag.fy, p.y), lado, altoDe(lado));
      return;
    }

    const z = zonaPorId(drag.id);
    if (!z) return;

    if (drag.modo === 'mover') {
      z.x = clamp(drag.orig.x + p.x - drag.fx, 0, 1 - z.w);
      z.y = clamp(drag.orig.y + p.y - drag.fy, 0, 1 - z.h);
    } else {
      const dx = p.x - drag.fx;
      const dy = (p.y - drag.fy) / PROPORCION;
      const maximo = Math.min(1 - z.x, (1 - z.y) / PROPORCION);
      z.w = clamp(drag.orig.w + (Math.abs(dx) > Math.abs(dy) ? dx : dy), ANCHO_MIN, maximo);
      z.h = altoDe(z.w);
    }

    const el = els.get(z.id);
    if (el) ubicar(el, z.x, z.y, z.w, z.h);
  }

  function onUp(ev) {
    if (!drag) return;
    const d = drag;
    drag = null;
    viewport.classList.remove('arrastrando');

    if (d.modo === 'pan') {
      if (!d.movido && !editando) seleccionar(null);
      return;
    }

    if (d.modo === 'crear') {
      ghost.remove();
      ghost = null;
      const p = fracDe(ev);
      const lado = ladoArrastre(d, p);
      if (lado < ANCHO_MIN) {
        crearZona(clamp(d.fx - ANCHO_DEF / 2, 0, 1 - ANCHO_DEF), clamp(d.fy - ALTO_DEF / 2, 0, 1 - ALTO_DEF), ANCHO_DEF);
      } else {
        crearZona(Math.min(d.fx, p.x), Math.min(d.fy, p.y), lado);
      }
      return;
    }

    if (d.movido) guardar(zonaPorId(d.id));
  }

  function onWheel(ev) {
    ev.preventDefault();
    const r = viewport.getBoundingClientRect();
    const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
    zoomEn(escala * factor, ev.clientX - r.left, ev.clientY - r.top);
  }

  function onKey(ev) {
    if (!document.getElementById('viewMapa').classList.contains('visible') || Swal.isVisible()) return;
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(ev.target.tagName)) return;

    if (ev.key === 'Escape') seleccionar(null);
    if ((ev.key === 'Delete' || ev.key === 'Backspace') && editando && selId) {
      ev.preventDefault();
      eliminarZona(selId);
    }
  }

  window.mostrarVista = vista => {
    const esMapa = vista === 'mapa';
    const esPred = vista === 'predictivo';
    document.getElementById('viewPanel').style.display = vista === 'panel' ? '' : 'none';
    document.getElementById('viewMapa').classList.toggle('visible', esMapa);
    document.getElementById('viewPred').classList.toggle('visible', esPred);
    document.getElementById('tabPanel').classList.toggle('active', vista === 'panel');
    document.getElementById('tabMapa').classList.toggle('active', esMapa);
    document.getElementById('tabPred').classList.toggle('active', esPred);
    if (esPred) window.predictivoMostrar?.();
    if (!esMapa) return;
    if (ajustePendiente) { ajustePendiente = false; ajustar(); }
    pintarEstados();
  };

  window.mapaToggleEdicion = () => {
    enviarNombres();
    editando = !editando;
    viewport.classList.toggle('editando', editando);
    const boton = document.getElementById('mpEdit');
    boton.classList.toggle('on', editando);
    boton.textContent = editando ? 'SALIR DE EDICIÓN' : 'MODO EDICIÓN';
    renderPanel();
  };

  window.mapaActualizar = pintarEstados;
  window.mapaRecibirZonas = recibirZonas;

  window.mapaRecibirConfig = data => {
    diasLimite = data.revision_dias || diasLimite;
  };

  window.mapaRecibirRevisiones = data => {
    revisiones = data.zonas || {};
    diasLimite = data.dias_limite || diasLimite;
    pintarEstados();
    if (!escribiendoEnPanel()) renderPanel();
  };

  window.mapaRecibirHistorial = data => {
    const lista = document.getElementById('msHistorial');
    if (!lista || data.zona_id !== selId) return;
    lista.innerHTML = '';
    const items = data.revisiones || [];
    if (!items.length) {
      lista.append(crear('div', 'ms-empty', 'Este equipo aún no tiene inspecciones. Imprime su QR y pégalo en el equipo.'));
      return;
    }
    items.forEach(r => lista.append(filaRevision(r)));
  };

  window.mapaMostrarFoto = data => {
    if (!data.foto) { aviso('No se encontró la foto'); return; }
    document.getElementById('fotoGrande').src = `data:image/jpeg;base64,${data.foto}`;
    document.getElementById('fotoOverlay').classList.add('visible');
  };

  document.addEventListener('DOMContentLoaded', () => {
    viewport  = document.getElementById('mapaViewport');
    canvas    = document.getElementById('mapaCanvas');
    plano     = document.getElementById('mapaPlano');
    contZonas = document.getElementById('mapaZonas');
    contPisos = document.getElementById('mpPisos');
    side      = document.getElementById('mapaSide');
    hint      = document.getElementById('mpHint');

    if (PISOS.length > 1) {
      PISOS.forEach(p => {
        const boton = crear('button', 'mp-btn mp-piso', `PISO ${p.num}`);
        boton.dataset.piso = p.num;
        boton.addEventListener('click', () => cambiarPiso(p.num));
        contPisos.append(boton);
      });
    }

    plano.src = `/mapa/${PISOS[0].plano}`;
    canvas.style.width  = `${PLANO_W}px`;
    canvas.style.height = `${PLANO_H}px`;
    aplicarTransform();
    renderPanel();

    viewport.addEventListener('pointerdown', onDown);
    viewport.addEventListener('wheel', onWheel, { passive: false });
    viewport.addEventListener('dblclick', ev => { if (!editando && !ev.target.closest('.zona')) ajustar(); });
    viewport.addEventListener('contextmenu', ev => ev.preventDefault());
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
    window.addEventListener('keydown', onKey);
  });
})();
