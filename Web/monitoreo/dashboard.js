const WS_URL      = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host || 'localhost:8080'}/ws/`;
const REGISTRO_VISIBLE = 10;
const REGISTRO_MAXIMO     = 50;

const ESCALAS = {
  temp: { campo: 'temperatura', max: 90,  bajo: false },
  humd: { campo: 'humedad',     max: 100, bajo: true  },
  pres: { campo: 'presion_bar', max: 6,   bajo: true  },
  humo: { campo: 'humo_ppm',    max: 700, bajo: false },
};
let umbrales = null;

const SENSORES = [
  { id: 'temperatura', corto: 'Temperatura',      largo: 'Temperatura ambiente' },
  { id: 'humedad',     corto: 'Humedad',          largo: 'Humedad relativa del aire' },
  { id: 'presion',     corto: 'Presión red',      largo: 'Presión de agua de la red húmeda' },
  { id: 'humo',        corto: 'Humo',             largo: 'Concentración de humo' },
  { id: 'detector',    corto: 'Detector de humo', largo: 'Detector de humo (autodiagnóstico)' },
  { id: 'fuga',        corto: 'Fuga de agua',     largo: 'Fuga de agua en la red' },
  { id: 'gabinete',    corto: 'Gabinete',         largo: 'Puerta del gabinete de red húmeda' },
  { id: 'llama',       corto: 'Llama',            largo: 'Sensor de llama infrarrojo' },
  { id: 'acceso',      corto: 'Acceso',           largo: 'Acceso al equipo despejado' },
  { id: 'extintor',    corto: 'Extintor',         largo: 'Extintor en su soporte' },
];

const LAMPARAS = [
  { k: 'det',   sensor: 'detector', falla: p => p.detector_activo === false },
  { k: 'fuga',  sensor: 'fuga',     falla: p => p.fuga_detectada === true },
  { k: 'gab',   sensor: 'gabinete', falla: p => p.gabinete_abierto === true },
  { k: 'llama', sensor: 'llama',    falla: p => p.llama_detectada === true },
  { k: 'acc',   sensor: 'acceso',   falla: p => p.acceso_obstruido === true },
  { k: 'ext',   sensor: 'extintor', falla: p => p.extintor_presente === false },
];

const SENSOR_POR_CLAVE = {
  temp: 'temperatura',
  humd: 'humedad',
  pres: 'presion',
  humo: 'humo',
  ...Object.fromEntries(LAMPARAS.map(l => [l.k, l.sensor])),
};

const nodos = new Map();
const TITULO_ORIGINAL = document.title;

let ws           = null;
let contadorPaquetes     = 0;
let contadorAlertas   = 0;
let nodoSeleccionado = null;

let configNodos = new Map();
let nodosPendientes = [];
let criticosPrevios = new Set();
let timerTitulo  = null;
let contextoAudio    = null;
let timerAlarma  = null;
let registroAlertas = [];
let registroExpandido = false;
let idEnEdicion   = null;
let timerAviso = null;
let pruebaAlarma = null;
let alarmaSilenciada = false;
let sesionActual = null;

const ROLES = { admin: 'Administrador', operador: 'Operador' };
const TEXTO_NIVEL = { CRITICO: 'Crítico', ADVERTENCIA: 'Advertencia', PREVENTIVA: 'Preventiva', OK: 'Normal' };
const FLECHAS = { izq: 'M15 6l-6 6 6 6', der: 'M9 6l6 6-6 6' };
let lateralesCerrados = leerLaterales();

function leerLaterales() {
  try { return JSON.parse(localStorage.getItem('laterales')) || {}; } catch (e) { return {}; }
}

function marcarBotonLateral(boton) {
  const cerrado = !!lateralesCerrados[boton.dataset.lateral];
  boton.title = cerrado ? 'Mostrar panel' : 'Esconder panel';
  boton.setAttribute('aria-expanded', String(!cerrado));
}

function aplicarLaterales() {
  const panel = document.getElementById('viewPanel');
  panel.classList.toggle('cerrado-izq', !!lateralesCerrados.izq);
  panel.classList.toggle('cerrado-der', !!lateralesCerrados.der);
  document.getElementById('viewPred').classList.toggle('cerrado-lista', !!lateralesCerrados.pred);
  document.querySelectorAll('[data-lateral]').forEach(marcarBotonLateral);
}

function alternarLateral(lado, cerrar = !lateralesCerrados[lado]) {
  lateralesCerrados[lado] = cerrar;
  try { localStorage.setItem('laterales', JSON.stringify(lateralesCerrados)); } catch (e) {}
  aplicarLaterales();
}

function botonLateral(lado, direccion) {
  const boton = crear('button', 'lat-btn');
  boton.type = 'button';
  boton.dataset.lateral = lado;
  boton.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${FLECHAS[direccion]}"/></svg>`;
  boton.addEventListener('click', () => alternarLateral(lado));
  marcarBotonLateral(boton);
  return boton;
}

function nivelDe(p) {
  const n = (p.nivel || '').toUpperCase();
  if (n === 'CRITICO')     return 'crit';
  if (n === 'ADVERTENCIA') return 'warn';
  if (p.alert && (p.alertas || []).length) return 'crit';
  return 'ok';
}

function crear(tag, clase, texto) {
  const el = document.createElement(tag);
  if (clase) el.className = clase;
  if (texto !== undefined) el.textContent = texto;
  return el;
}

function criticoSinDatos(n) {
  return !n.online && !!n.latest && nivelDe(n.latest) === 'crit';
}

function escapar(texto) {
  const reemplazos = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(texto).replace(/[&<>"']/g, c => reemplazos[c]);
}

function sensorPorId(id) {
  return SENSORES.find(s => s.id === id);
}

function textoHora(iso) {
  const fecha = new Date(iso);
  const hora = fecha.toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
  if (fecha.toDateString() === new Date().toDateString()) return hora;
  return `${fecha.toLocaleDateString('es-CL', { day: '2-digit', month: '2-digit' })} ${hora}`;
}

function textoUltimaLectura(node) {
  return node && node.ultima ? `Última lectura: ${textoHora(node.ultima)}` : 'Sin lecturas';
}

function metricaHTML(k, sensorId, unit) {
  const s = sensorPorId(sensorId);
  return `
    <div class="ncm" data-k="${k}" title="${s.largo}">
      <div class="ncm-top">
        <span class="ncm-label">${s.corto}</span>
        <span class="ncm-read"><span class="ncm-value">--</span><span class="ncm-unit">${unit}</span></span>
      </div>
      <div class="ncm-track"><div class="ncm-fill"></div><div class="ncm-danger"></div></div>
    </div>`;
}

function lamparaHTML(k, sensorId) {
  const s = sensorPorId(sensorId);
  return `
    <div class="lamprow" data-k="${k}" title="${s.largo}">
      <span class="lamp"></span><span class="lamp-txt">${s.corto}</span>
    </div>`;
}

function crearTarjeta(node) {
  const el = document.createElement('div');
  el.className = 'ncard';
  el.innerHTML = `
    <div class="ncard-head">
      <div>
        <div class="ncard-zona"></div>
        <div class="ncard-hora"></div>
      </div>
      <div class="ncard-nivel"></div>
    </div>
    <div class="ncard-metrics">
      ${metricaHTML('temp', 'temperatura', '°C')}
      ${metricaHTML('humd', 'humedad', '%')}
      ${metricaHTML('pres', 'presion', 'bar')}
      ${metricaHTML('humo', 'humo', 'ppm')}
    </div>
    <div class="ncard-lamps">
      ${LAMPARAS.map(l => lamparaHTML(l.k, l.sensor)).join('')}
    </div>`;

  el.addEventListener('click', () => seleccionarNodo(node.id));
  document.getElementById('nodeGrid').appendChild(el);

  const q = s => el.querySelector(s);
  node.el = {
    root:  el,
    zona:  q('.ncard-zona'),
    hora:  q('.ncard-hora'),
    nivel: q('.ncard-nivel'),
    temp:  q('[data-k="temp"]'),
    humd:  q('[data-k="humd"]'),
    pres:  q('[data-k="pres"]'),
    humo:  q('[data-k="humo"]'),
  };
  LAMPARAS.forEach(l => { node.el[l.k] = q(`[data-k="${l.k}"]`); });
  pintarUmbrales(node);
}

function pintarUmbrales(node) {
  if (!umbrales || !node.el) return;
  ['temp', 'humd', 'pres', 'humo'].forEach(k => {
    const esc  = ESCALAS[k];
    const pct  = (umbrales[esc.campo] / esc.max) * 100;
    const zona = node.el[k].querySelector('.ncm-danger');
    node.el[k].querySelector('.ncm-track').classList.add(esc.bajo ? 'bajo' : 'alto');
    if (esc.bajo) { zona.style.left = '0'; zona.style.width = `${pct}%`; }
    else          { zona.style.left = `${pct}%`; zona.style.right = '0'; }
  });
}

function aplicarConfig(data) {
  umbrales = data.umbrales || umbrales;
  nodos.forEach(pintarUmbrales);
  window.mapaRecibirConfig?.(data);
}

function ponerMetrica(el, k, val, hot) {
  const esc = ESCALAS[k];
  const num = typeof val === 'number';
  el.querySelector('.ncm-value').textContent = num ? (k === 'humo' ? val : val.toFixed(1)) : '--';
  el.querySelector('.ncm-fill').style.width = num ? `${Math.max(0, Math.min(100, (val / esc.max) * 100))}%` : '0%';
  el.classList.toggle('hot', !!hot);
}

function ponerLampara(el, bad, activa) {
  el.classList.toggle('bad', activa && bad);
  el.classList.toggle('ok', activa && !bad);
}

function actualizarTarjeta(node) {
  if (!node.el) crearTarjeta(node);
  const e = node.el;
  e.root.className = 'ncard ' + node.nivel + (node.id === nodoSeleccionado ? ' selected' : '');
  e.zona.textContent = node.zona || '—';
  e.hora.textContent = textoUltimaLectura(node);
  e.nivel.textContent =
    node.nivel === 'crit' ? 'Crítico' :
    node.nivel === 'warn' ? 'Advertencia' :
    node.nivel === 'offline' ? (node.latest ? 'Sin conexión' : 'Esperando') : 'Normal';

  const cfg = configNodos.get(node.id);
  const has = k => !cfg || !Array.isArray(cfg.sensores) || !cfg.sensores.length || cfg.sensores.includes(k);
  Object.entries(SENSOR_POR_CLAVE).forEach(([clave, sensor]) => {
    e[clave].style.display = has(sensor) ? '' : 'none';
  });

  const p = node.latest;
  if (!p) {
    ['temp', 'humd', 'pres', 'humo'].forEach(k => ponerMetrica(e[k], k, null, false));
    LAMPARAS.forEach(l => ponerLampara(e[l.k], false, false));
    return;
  }

  const A = p.alertas || [];
  ponerMetrica(e.temp, 'temp', p.temperatura, A.some(a => a.startsWith('TEMP')));
  ponerMetrica(e.humd, 'humd', p.humedad,     A.some(a => a.startsWith('HUMEDAD')));
  ponerMetrica(e.pres, 'pres', p.presion_bar, A.some(a => a.startsWith('PRESION')));
  ponerMetrica(e.humo, 'humo', p.humo_ppm,    A.some(a => a.startsWith('HUMO')));

  LAMPARAS.forEach(l => ponerLampara(e[l.k], l.falla(p), true));
}

function obtenerNodo(id, zona) {
  let node = nodos.get(id);
  if (!node) {
    node = { id, zona: zona || '—', online: false, latest: null, nivel: 'offline' };
    nodos.set(id, node);
  }
  return node;
}

function actualizarNodo(p) {
  const id = p.node_id || 'nodo';
  const node = obtenerNodo(id, p.zona);
  node.zona   = p.zona || node.zona;
  node.online = true;
  node.latest = p;
  node.ultima = p.server_ts || node.ultima;
  node.nivel  = nivelDe(p);

  actualizarTarjeta(node);
  if (!nodoSeleccionado) seleccionarNodo(id);

  recalcularGlobal();
}

function seleccionarNodo(id) {
  nodoSeleccionado = id;
  nodos.forEach(n => { if (n.el) n.el.root.classList.toggle('selected', n.id === id); });
}

function actualizarEstadoNodos(statusNodes) {
  Object.entries(statusNodes).forEach(([id, info]) => {
    const node = obtenerNodo(id, info.zona);
    node.online = !!info.online;
    node.zona   = info.zona || node.zona;
    node.ultima = info.last_seen || node.ultima;
    node.nivel  = node.online ? (node.latest ? nivelDe(node.latest) : 'ok') : 'offline';
    actualizarTarjeta(node);
    if (!nodoSeleccionado) seleccionarNodo(id);
  });
  recalcularGlobal();
}

function aplicarConfigNodos(list, pendientes) {
  configNodos = new Map(list.map(n => [n.node_id, n]));
  nodosPendientes = pendientes;
  const contador = document.getElementById('nmContador');
  contador.hidden = !pendientes.length;
  contador.textContent = pendientes.length === 1 ? '1 nuevo' : `${pendientes.length} nuevos`;

  configNodos.forEach((cfg, id) => {
    const node = obtenerNodo(id, cfg.zona);
    node.zona = cfg.zona || node.zona;
    actualizarTarjeta(node);
  });

  [...nodos.keys()].forEach(id => {
    const n = nodos.get(id);
    if (!configNodos.has(id)) {
      if (n.el) n.el.root.remove();
      nodos.delete(id);
      if (nodoSeleccionado === id) nodoSeleccionado = null;
    }
  });

  if (document.getElementById('nodeModal').classList.contains('visible')) dibujarListaNodos();
  recalcularGlobal();
}

function procesarPaquete(p) {
  contadorPaquetes++;
  document.getElementById('sPkts').textContent = contadorPaquetes;
  actualizarNodo(p);
}

function recalcularGlobal() {
  let online = 0;
  const critIds = [], critZonas = [], warnZonas = [];
  nodos.forEach(n => {
    if (criticoSinDatos(n)) { critIds.push(n.id); critZonas.push(`${n.zona} (sin datos)`); return; }
    if (!n.online) return;
    online++;
    if (n.nivel === 'crit') { critIds.push(n.id); critZonas.push(n.zona); }
    else if (n.nivel === 'warn') { warnZonas.push(n.zona); }
  });

  document.getElementById('sNodos').textContent = online;
  document.getElementById('roNodosVal').textContent = `${online}/${nodos.size}`;

  document.getElementById('roAlertas').classList.toggle('hot', critIds.length > 0);
  document.getElementById('roAlertasVal').textContent = critIds.length + warnZonas.length;

  const sp       = document.getElementById('statePanel');
  const spLevel  = document.getElementById('spLevel');
  const spDetail = document.getElementById('spDetail');
  const banner   = document.getElementById('critBanner');
  const mark     = document.getElementById('hdrMark');

  let estado;
  if (critIds.length) {
    estado = 'crit';
    spLevel.textContent  = 'Crítico';
    spDetail.textContent = `${critIds.length} zona(s) requiere acción inmediata`;
    banner.className = 'crit-banner visible';
    banner.textContent = `ALERTA CRÍTICA — ${critZonas.join('  |  ')}`;
  } else if (warnZonas.length) {
    estado = 'warn';
    spLevel.textContent  = 'Advertencia';
    spDetail.textContent = `${warnZonas.length} zona(s) requiere atención`;
    banner.className = 'crit-banner';
  } else if (online) {
    estado = 'ok';
    spLevel.textContent  = 'Sistema normal';
    spDetail.textContent = `${online} zona(s) en rango normal`;
    banner.className = 'crit-banner';
  } else {
    estado = '';
    spLevel.textContent  = 'Esperando datos';
    spDetail.textContent = 'Sin nodos aún';
    banner.className = 'crit-banner';
  }
  sp.className   = `state-panel ${estado}`;
  mark.className = `hdr-mark ${estado}`;
  document.getElementById('rielEstado').className = `lat-lamp ${estado}`;
  const cuenta = document.getElementById('rielAlertas');
  cuenta.textContent = critIds.length + warnZonas.length || '';
  cuenta.className = `lat-cuenta ${critIds.length ? 'crit' : 'warn'}`;

  const newCrit = critIds.filter(id => !criticosPrevios.has(id));
  if (critIds.length) {
    modoCritico(true);
    if (newCrit.length) {
      seleccionarNodo(newCrit[0]);
      if (lateralesCerrados.izq) alternarLateral('izq', false);
    }
  } else {
    modoCritico(false);
  }
  criticosPrevios = new Set(critIds);

  window.mapaActualizar?.();
}

function modoCritico(active) {
  const sonar = active || pruebaAlarma !== null;
  document.getElementById('nodeGrid').classList.toggle('has-critical', active);
  document.getElementById('critVignette').classList.toggle('active', sonar);
  if (sonar) {
    iniciarParpadeoTitulo();
    if (alarmaSilenciada && pruebaAlarma === null) detenerAlarma(); else iniciarAlarma();
  } else {
    detenerParpadeoTitulo();
    detenerAlarma();
  }
  document.getElementById('btnReconocer').classList.toggle('visible', active && !alarmaSilenciada);
}

function probarAlarma() {
  habilitarAudio();
  enviarComando({ cmd: 'probar_alarma' });
}

function mostrarPruebaAlarma(segundos) {
  clearTimeout(pruebaAlarma);
  pruebaAlarma = setTimeout(() => {
    pruebaAlarma = null;
    modoCritico(criticosPrevios.size > 0);
  }, segundos * 1000);
  avisoGestion('Prueba de alarma: no es una alerta real');
  modoCritico(criticosPrevios.size > 0);
}

function reconocerAlarma() {
  if (!enviarComando({ cmd: 'reconocer_alarma' })) aplicarAlarma(true);
}

function leerToken() {
  try { return localStorage.getItem('sesion') || ''; } catch (e) { return ''; }
}

function guardarToken(token) {
  try { if (token) localStorage.setItem('sesion', token); else localStorage.removeItem('sesion'); } catch (e) {}
}

function iniciarSesion() {
  const token = leerToken();
  if (token) enviarComando({ cmd: 'login', token });
  else mostrarLogin('');
}

function mostrarLogin(mensaje) {
  guardarToken('');
  sesionActual = null;
  window.cerrarMenuUsuario?.();
  document.querySelectorAll('.modal-overlay.visible').forEach(m => m.classList.remove('visible'));
  document.getElementById('loginError').textContent = mensaje || '';
  document.getElementById('loginOverlay').classList.add('visible');
  const usuario = document.getElementById('loginUsuario');
  (usuario.value ? document.getElementById('loginClave') : usuario).focus();
}

function iniciales(nombre) {
  return nombre.split(/\s+/).filter(Boolean).slice(0, 2).map(p => p[0]).join('').toUpperCase() || '?';
}

function mostrarSesion() {
  if (!sesionActual) return;
  document.getElementById('muAvatar').textContent = iniciales(sesionActual.nombre);
  document.getElementById('muNombre').textContent = sesionActual.nombre;
  document.getElementById('muDetalle').textContent = `${sesionActual.usuario} · ${ROLES[sesionActual.rol] || sesionActual.rol}`;
}

function aplicarSesion(datos) {
  sesionActual = { id: datos.usuario_id, usuario: datos.usuario, nombre: datos.nombre, rol: datos.rol };
  guardarToken(datos.token);
  document.body.classList.toggle('rol-operador', datos.rol !== 'admin');
  mostrarSesion();
  document.getElementById('loginClave').value = '';
  document.getElementById('loginOverlay').classList.remove('visible');
}

function enviarLogin(ev) {
  ev.preventDefault();
  const usuario = document.getElementById('loginUsuario').value.trim();
  const clave = document.getElementById('loginClave').value;
  const error = document.getElementById('loginError');
  if (!usuario || !clave) { error.textContent = 'Escribe tu usuario y tu clave.'; return; }
  error.textContent = '';
  if (!enviarComando({ cmd: 'login', usuario, clave })) error.textContent = 'Sin conexión con el servidor.';
}

function temaClaro() {
  return document.documentElement.dataset.tema === 'claro';
}

function mostrarTema() {
  document.getElementById('muTema').textContent = temaClaro() ? 'Modo oscuro' : 'Modo claro';
}

function alternarTema() {
  if (temaClaro()) delete document.documentElement.dataset.tema;
  else document.documentElement.dataset.tema = 'claro';
  try { localStorage.setItem('tema', temaClaro() ? 'claro' : 'oscuro'); } catch (e) {}
  mostrarTema();
}

function cerrarSesion() {
  enviarComando({ cmd: 'cerrar_sesion', token: leerToken() });
  guardarToken('');
  location.reload();
}

function aplicarAlarma(silenciada) {
  alarmaSilenciada = silenciada;
  modoCritico(criticosPrevios.size > 0);
}

function iniciarParpadeoTitulo() {
  if (timerTitulo) return;
  let on = false;
  timerTitulo = setInterval(() => {
    document.title = on ? TITULO_ORIGINAL : 'ALERTA CRÍTICA — CIMUBB';
    on = !on;
  }, 700);
}

function detenerParpadeoTitulo() {
  if (!timerTitulo) return;
  clearInterval(timerTitulo); timerTitulo = null;
  document.title = TITULO_ORIGINAL;
}

function iniciarAlarma() {
  if (timerAlarma) return;
  pitido();
  timerAlarma = setInterval(pitido, 1600);
}

function detenerAlarma() {
  if (!timerAlarma) return;
  clearInterval(timerAlarma); timerAlarma = null;
}

function habilitarAudio() {
  if (!contextoAudio) { try { contextoAudio = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) {} }
  if (contextoAudio && contextoAudio.state === 'suspended') contextoAudio.resume();
}

function pitido() {
  habilitarAudio();
  if (!contextoAudio) return;
  const t = contextoAudio.currentTime;
  [880, 1320].forEach((freq, i) => {
    const o = contextoAudio.createOscillator(), g = contextoAudio.createGain();
    o.type = 'square'; o.frequency.value = freq;
    o.connect(g); g.connect(contextoAudio.destination);
    const start = t + i * 0.18;
    g.gain.setValueAtTime(0.0001, start);
    g.gain.exponentialRampToValueAtTime(0.22, start + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, start + 0.16);
    o.start(start); o.stop(start + 0.17);
  });
}

function cargarRegistro(entries) {
  registroAlertas = entries || [];
  dibujarRegistro();
}

function agregarAlerta(entry) {
  registroAlertas.unshift(entry);
  if (registroAlertas.length > REGISTRO_MAXIMO) registroAlertas.pop();
  contadorAlertas++;
  document.getElementById('sAlerts').textContent = contadorAlertas;
  document.getElementById('sLastAlert').textContent = new Date().toLocaleTimeString('es-CL', { hourCycle: 'h23' });
  if (entry.nivel === 'CRITICO' && alarmaSilenciada) aplicarAlarma(false);
  dibujarRegistro();
}

function marcarResuelta(id, fecha) {
  const entry = registroAlertas.find(e => e.id === id);
  if (!entry) return;
  entry.resuelta_en = fecha;
  dibujarRegistro();
}

function marcarReconocidas(datos) {
  registroAlertas.filter(e => (datos.ids || []).includes(e.id)).forEach(e => {
    e.reconocida_en = datos.reconocida_en;
    e.reconocida_por = datos.reconocida_por;
  });
  dibujarRegistro();
}

function textoAlerta(a, e) {
  if (e.origen === 'analisis') return escapar(a.split(': ').slice(1).join(': ') || a);
  if (a.includes('NODO_SIN_DATOS')) return `Nodo: <span class="el-bad">dejó de enviar datos</span>`;
  if (a.startsWith('SENSOR_SIN_LECTURA_')) {
    const sensor = sensorPorId(a.slice(19).toLowerCase());
    return `${escapar(sensor ? sensor.largo : a.slice(19))}: <span class="el-bad">sin lectura (¿desconectado?)</span>`;
  }
  if (a.includes('TEMP_ALTA')) return `Temperatura ambiente: <span class="el-bad">${e.temperatura?.toFixed(1)}°C (alta)</span>`;
  if (a.includes('HUMEDAD_BAJA')) return `Humedad relativa: <span class="el-bad">${e.humedad?.toFixed(1)}% (baja)</span>`;
  if (a.includes('PRESION_BAJA')) return `Presión de red: <span class="el-bad">${e.presion_bar?.toFixed(1)} bar (baja)</span>`;
  if (a.includes('HUMO_ALTO')) return `Concentración de humo: <span class="el-bad">${e.humo_ppm} ppm (alta)</span>`;
  if (a.includes('DETECTOR_SIN_RESPUESTA')) return `Detector de humo: <span class="el-bad">no responde</span>`;
  if (a.includes('FUGA_DETECTADA')) return `Fuga de agua: <span class="el-bad">detectada</span>`;
  if (a.includes('GABINETE_ABIERTO')) return `Gabinete de red húmeda: <span class="el-bad">abierto</span>`;
  if (a.includes('LLAMA_DETECTADA')) return `Sensor de llama: <span class="el-bad">llama detectada</span>`;
  if (a.includes('ACCESO_OBSTRUIDO')) return `Acceso al equipo: <span class="el-bad">obstruido</span>`;
  if (a.includes('EXTINTOR_RETIRADO')) return `Extintor: <span class="el-bad">retirado de su soporte</span>`;
  return escapar(a);
}

function dibujarRegistro() {
  const container = document.getElementById('eventLogList');
  const toggle = document.getElementById('elToggle');

  if (registroAlertas.length > REGISTRO_VISIBLE) {
    toggle.style.display = '';
    toggle.textContent = registroExpandido ? 'Ver menos' : `Ver todos (${registroAlertas.length})`;
  } else {
    toggle.style.display = 'none';
  }

  if (!registroAlertas.length) {
    container.innerHTML = '<div class="el-empty">Sin alertas</div>';
    return;
  }

  const visibles = registroExpandido ? registroAlertas : registroAlertas.slice(0, REGISTRO_VISIBLE);
  container.innerHTML = '';
  visibles.forEach(e => {
    const nivel = e.nivel?.toUpperCase() || 'OK';
    const cssClase = { CRITICO: 'crit', ADVERTENCIA: 'warn', PREVENTIVA: 'prev' }[nivel] || 'ok';

    const row = document.createElement('div');
    row.className = `el-row ${cssClase}${e.resuelta_en ? ' resuelta' : ''}`;

    const fecha = e.creado_en ? new Date(e.creado_en) : null;
    const ts = fecha ? `${fecha.toLocaleDateString('es-CL', { day: '2-digit', month: '2-digit' })} ${fecha.toLocaleTimeString('es-CL', { hourCycle: 'h23' })}` : '—';
    const zona = e.zona || '—';
    let estado = e.resuelta_en ? 'Resuelta' : 'Activa';
    if (e.reconocida_en) estado += e.reconocida_por ? `, reconocida por ${escapar(e.reconocida_por)}` : ', reconocida';

    row.innerHTML = `
      <div class="el-head">
        <div>
          <div class="el-time">${ts}</div>
          <div class="el-src" title="${escapar(e.node_id || '')}">${escapar(zona)}</div>
        </div>
        <span class="el-badge ${cssClase}">${TEXTO_NIVEL[nivel] || escapar(nivel)}</span>
      </div>
      <div class="el-details">
        ${(e.alertas || []).map(a => `<div class="el-item">${textoAlerta(a, e)}</div>`).join('')}
      </div>
      <div class="el-estado">${estado}</div>
    `;

    container.appendChild(row);
  });
}

function alternarRegistro() {
  registroExpandido = !registroExpandido;
  dibujarRegistro();
}

function limpiarPantalla() {
  registroAlertas = [];
  registroExpandido = false;
  dibujarRegistro();
}

function abrirGestionNodos() {
  document.getElementById('nodeModal').classList.add('visible');
  ocultarFormularioNodo();
}

function cerrarGestionNodos() {
  document.getElementById('nodeModal').classList.remove('visible');
}

function dibujarSelectorSensores() {
  document.getElementById('nmSensores').innerHTML = SENSORES.map(s => `
    <label class="nm-sen">
      <input type="checkbox" value="${s.id}" checked>
      <span class="nm-sen-name">${s.largo}</span>
    </label>`).join('');
}

function dibujarPendientes() {
  const box = document.getElementById('nmPendientes');
  box.innerHTML = '';
  if (!nodosPendientes.length) return;
  box.innerHTML = `
    <div class="nm-pend-titulo">Nodos nuevos detectados</div>
    <div class="nm-help">Estas placas enviaron datos con un ID que no estaba registrado. Sus lecturas se guardan igual. Indica si es un nodo nuevo o si reemplaza a uno que ya existe.</div>`;
  nodosPendientes.forEach(p => {
    const row = document.createElement('div');
    row.className = 'nm-row pendiente';
    row.innerHTML = `
      <div class="nm-info">
        <div class="nm-id"></div>
        <div class="nm-meta"></div>
      </div>
      <div class="nm-btns">
        <button>Agregar como nuevo</button>
        <button>Reemplaza a…</button>
      </div>`;
    const sens = (p.sensores || []).map(id => sensorPorId(id)?.corto || id).join(' · ') || 'sin sensores';
    row.querySelector('.nm-id').textContent = p.node_id;
    row.querySelector('.nm-meta').textContent = p.visto ? `${sens} · último dato ${textoHora(p.visto)}` : sens;
    const [aceptar, reemplazar] = row.querySelectorAll('button');
    aceptar.addEventListener('click', () => aceptarNodo(p.node_id));
    reemplazar.addEventListener('click', () => reemplazarNodo(p.node_id));
    box.appendChild(row);
  });
}

function aceptarNodo(id) {
  if (!enviarComando({ cmd: 'aceptar_nodo', node_id: id })) return;
  avisoGestion(`Agregado como nodo nuevo: ${id}`);
}

async function reemplazarNodo(id) {
  const opciones = {};
  [...configNodos.values()]
    .sort((a, b) => Number(!!nodos.get(a.node_id)?.online) - Number(!!nodos.get(b.node_id)?.online) || a.zona.localeCompare(b.zona))
    .forEach(cfg => { opciones[cfg.node_id] = escapar(`${cfg.zona} (${cfg.node_id})`); });
  if (!Object.keys(opciones).length) {
    avisoGestion('No hay nodos registrados para reemplazar.');
    return;
  }
  const respuesta = await Swal.fire({
    titleText: `¿A qué nodo reemplaza ${id}?`,
    text: `El nodo elegido pasa a llamarse ${id} y conserva su zona, sensores, ubicación en el mapa e historial. No se borra nada.`,
    input: 'select',
    inputOptions: opciones,
    inputPlaceholder: 'Elige el nodo',
    inputValidator: valor => valor ? undefined : 'Elige un nodo.',
    showCancelButton: true,
    confirmButtonText: 'Reemplazar',
    cancelButtonText: 'Cancelar',
    reverseButtons: true,
    buttonsStyling: false,
    customClass: CLASES_SWAL,
  });
  if (!respuesta.isConfirmed) return;
  if (!enviarComando({ cmd: 'reemplazar_nodo', node_id: id, reemplaza: respuesta.value })) return;
  avisoGestion(`${id} reemplaza a ${respuesta.value}`);
}

function dibujarListaNodos() {
  dibujarPendientes();
  const box = document.getElementById('nmList');
  box.innerHTML = '';
  if (!configNodos.size) {
    box.innerHTML = '<div class="nm-empty">Todavía no hay nodos.</div>';
    return;
  }
  configNodos.forEach(cfg => {
    const row = document.createElement('div');
    row.className = 'nm-row' + (cfg.node_id === idEnEdicion ? ' editing' : '');
    row.innerHTML = `
      <div class="nm-info">
        <div class="nm-id"></div>
        <div class="nm-meta"></div>
      </div>
      <div class="nm-btns">
        <button>Editar</button>
        <button class="danger">Eliminar</button>
      </div>`;
    const sens = (cfg.sensores || []).map(id => sensorPorId(id)?.corto || id).join(' · ') || 'sin sensores';
    row.querySelector('.nm-id').textContent = cfg.zona;
    row.querySelector('.nm-meta').textContent = `${cfg.node_id} · ${sens}`;
    const [editar, eliminar] = row.querySelectorAll('button');
    editar.addEventListener('click', () => editarNodo(cfg.node_id));
    eliminar.addEventListener('click', () => eliminarNodo(cfg.node_id));
    box.appendChild(row);
  });
}

function siguienteIdNodo() {
  const numeros = [...configNodos.keys()]
    .map(id => /^ESP32-Nodo-(\d+)$/.exec(id))
    .filter(Boolean)
    .map(m => Number(m[1]));
  const siguiente = (numeros.length ? Math.max(...numeros) : 0) + 1;
  return `ESP32-Nodo-${String(siguiente).padStart(2, '0')}`;
}

function mostrarFormularioNodo(cfg) {
  idEnEdicion = cfg ? cfg.node_id : null;
  document.getElementById('nmIdCampo').style.display = cfg ? 'none' : '';
  document.getElementById('nmId').value = cfg ? '' : siguienteIdNodo();
  document.getElementById('nmFormTitle').textContent = cfg ? `Editar «${cfg.zona}»` : 'Preparar nodo nuevo';
  document.getElementById('nmZona').value = cfg ? cfg.zona : '';
  document.querySelectorAll('#nmSensores input').forEach(chk => {
    chk.checked = cfg ? (cfg.sensores || []).includes(chk.value) : true;
  });
  document.getElementById('nmSave').textContent = cfg ? 'Guardar cambios' : 'Guardar nodo';
  document.getElementById('nmError').textContent = '';
  document.getElementById('nmNuevo').style.display = 'none';

  const form = document.getElementById('nmForm');
  form.classList.add('visible');
  dibujarListaNodos();
  form.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  document.getElementById('nmZona').focus();
}

function ocultarFormularioNodo() {
  idEnEdicion = null;
  document.getElementById('nmForm').classList.remove('visible');
  document.getElementById('nmNuevo').style.display = '';
  dibujarListaNodos();
}

function prepararNodoNuevo() {
  mostrarFormularioNodo(null);
}

function editarNodo(id) {
  const cfg = configNodos.get(id);
  if (cfg) mostrarFormularioNodo(cfg);
}

function avisoGestion(texto) {
  const aviso = document.getElementById('nmAviso');
  aviso.textContent = texto;
  aviso.classList.add('visible');
  clearTimeout(timerAviso);
  timerAviso = setTimeout(() => aviso.classList.remove('visible'), 3000);
}

function guardarFormularioNodo() {
  const error = document.getElementById('nmError');
  const id = idEnEdicion || document.getElementById('nmId').value.trim();
  const zona = document.getElementById('nmZona').value.trim();
  const sensores = [...document.querySelectorAll('#nmSensores input:checked')].map(c => c.value);

  if (!id) { error.textContent = 'Escribe el ID del nodo.'; return; }
  if (!idEnEdicion && configNodos.has(id)) { error.textContent = 'Ya existe un nodo con ese ID.'; return; }
  if (!zona) { error.textContent = 'Escribe el nombre de la zona.'; return; }
  if (!sensores.length) { error.textContent = 'Marca al menos un sensor.'; return; }
  if (!enviarComando({ cmd: idEnEdicion ? 'editar_nodo' : 'crear_nodo', node_id: id, zona, sensores })) {
    error.textContent = 'Sin conexión con el servidor. Inténtalo de nuevo.';
    return;
  }

  ocultarFormularioNodo();
  avisoGestion(`Guardado ✓  ${zona}`);
}

const CLASES_SWAL = {
  popup: 'sw-caja', title: 'sw-titulo', htmlContainer: 'sw-texto', actions: 'sw-acciones',
  confirmButton: 'sw-boton peligro', cancelButton: 'sw-boton',
};

async function confirmar(titulo, texto, boton) {
  const respuesta = await Swal.fire({
    title: titulo,
    text: texto,
    icon: 'warning',
    showCancelButton: true,
    confirmButtonText: boton,
    cancelButtonText: 'Cancelar',
    reverseButtons: true,
    focusCancel: true,
    buttonsStyling: false,
    customClass: CLASES_SWAL,
  });
  return respuesta.isConfirmed;
}

async function eliminarNodo(id) {
  const cfg = configNodos.get(id);
  const nombre = cfg ? `«${cfg.zona}»` : id;
  if (!await confirmar(`¿Eliminar ${nombre}?`, `${id}. Su historial se conserva. Si la placa sigue encendida, aparecerá como nodo nuevo detectado.`, 'Eliminar')) return;
  if (idEnEdicion === id) ocultarFormularioNodo();
  enviarComando({ cmd: 'eliminar_nodo', node_id: id });
  avisoGestion(`Eliminado: ${cfg ? cfg.zona : id}`);
}


function conectarWS() {
  actualizarEnlace('connecting');
  ws = new WebSocket(WS_URL);

  ws.onopen = () => { actualizarEnlace('connected'); iniciarSesion(); };

  ws.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data);
      switch (data.type) {
        case 'login_ok':        aplicarSesion(data); break;
        case 'login_error':     mostrarLogin(data.mensaje); break;
        case 'history':         if (Array.isArray(data.data)) data.data.forEach(procesarPaquete); break;
        case 'node_status':     actualizarEstadoNodos(data.nodes || {}); break;
        case 'nodos_config':    aplicarConfigNodos(data.nodos || [], data.pendientes || []); break;
        case 'mapa_config':     window.mapaRecibirZonas?.(data.zonas || []); break;
        case 'alert_log':       cargarRegistro(data.data || []); break;
        case 'alert_log_entry': agregarAlerta(data.entry); break;
        case 'alerta_resuelta': marcarResuelta(data.id, data.resuelta_en); break;
        case 'alertas_reconocidas': marcarReconocidas(data); break;
        case 'usuarios':        window.usuariosRecibir?.(data); break;
        case 'usuario_error':   window.usuariosError?.(data.mensaje); break;
        case 'perfil_ok':
        case 'perfil_error':    window.perfilRespuesta?.(data); break;
        case 'alarma_estado':
          if (data.prueba) mostrarPruebaAlarma(data.segundos || 8);
          else aplicarAlarma(!!data.silenciada);
          break;
        case 'error_comando':   avisoGestion(data.mensaje); break;
        case 'config':          aplicarConfig(data); break;
        case 'revisiones_resumen': window.mapaRecibirRevisiones?.(data); break;
        case 'revisiones_zona': window.mapaRecibirHistorial?.(data); break;
        case 'foto_revision':   window.mapaMostrarFoto?.(data); break;
        case 'analisis_resumen': window.predictivoResumen?.(data.nodos || []); break;
        case 'analisis_detalle': window.predictivoDetalle?.(data.detalle); break;
        default:                procesarPaquete(data);
      }
    } catch (e) {
      console.error('[WS] Mensaje no procesado:', e);
    }
  };

  ws.onclose = () => {
    actualizarEnlace('disconnected');
    setTimeout(conectarWS, 6000);
  };

  ws.onerror = () => actualizarEnlace('disconnected');
}

function enviarComando(obj) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  ws.send(JSON.stringify(obj));
  return true;
}

function actualizarEnlace(state) {
  const ro  = document.getElementById('roEnlace');
  const txt = document.getElementById('roEnlaceVal');
  ro.classList.remove('live');
  if (state === 'connected') {
    ro.classList.add('live');
    txt.textContent = 'Activo';
  } else if (state === 'disconnected') {
    txt.textContent = 'Caído';
  } else {
    txt.textContent = '···';
  }
}

document.addEventListener('click', habilitarAudio, { once: true });
document.addEventListener('DOMContentLoaded', () => {
  dibujarSelectorSensores();
  mostrarTema();
  document.getElementById('latIzq').prepend(botonLateral('izq', 'izq'));
  document.getElementById('latDer').prepend(botonLateral('der', 'der'));
  aplicarLaterales();
  const overlay = document.getElementById('nodeModal');
  overlay.addEventListener('click', (ev) => { if (ev.target === overlay) cerrarGestionNodos(); });
  document.getElementById('loginForm').addEventListener('submit', enviarLogin);
  conectarWS();
});
