(() => {
  'use strict';

  const FOTO_MAX_BYTES = 450 * 1024;
  const ESTADOS = { ok: 'OK', observacion: 'Con observación', falla: 'Falla' };
  const TIPOS = {
    red_humeda: { nombre: 'Red húmeda', icono: '<img src="/mapa/icono-red-humeda.png" alt="">' },
    extintor:   { nombre: 'Extintor',   icono: '<img src="/mapa/icono-extintor.png" alt="">' },
    detector:   { nombre: 'Detector de humo', icono: '<span class="ico-texto">DH</span>' },
  };

  const zonaId = new URLSearchParams(location.search).get('z');
  const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host || 'localhost:8080'}/ws/inspeccion`;

  let ws = null;
  let items = [];
  let respuestas = {};
  let foto = null;
  let esperando = null;
  let nombreSesion = null;

  const $ = id => document.getElementById(id);

  function leerToken() {
    try { return localStorage.getItem('sesion') || ''; } catch (e) { return ''; }
  }

  function guardarToken(token) {
    try { if (token) localStorage.setItem('sesion', token); else localStorage.removeItem('sesion'); } catch (e) {}
  }

  function mostrarSesion(nombre) {
    nombreSesion = nombre || null;
    if (!nombreSesion) guardarToken('');
    $('nombreSesion').textContent = nombreSesion || '';
    $('bloqueSesion').classList.toggle('visible', !!nombreSesion);
    $('bloqueIngreso').classList.toggle('oculto', !!nombreSesion);
  }

  function cambiarUsuario() {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ cmd: 'cerrar_sesion', token: leerToken() }));
    mostrarSesion(null);
    $('usuario').focus();
  }

  function mostrarAviso(texto) {
    $('aviso').textContent = texto;
    $('aviso').classList.toggle('visible', !!texto);
  }

  function conectar() {
    if (ws && ws.readyState === WebSocket.OPEN) return Promise.resolve();
    return new Promise((resolver, rechazar) => {
      ws = new WebSocket(url);
      ws.onopen = () => resolver();
      ws.onerror = () => rechazar(new Error('sin conexión'));
      ws.onclose = () => { if (esperando) { esperando({ type: 'revision_error', mensaje: 'Se perdió la conexión. Inténtalo de nuevo.' }); esperando = null; } };
      ws.onmessage = ev => recibir(JSON.parse(ev.data));
    });
  }

  function recibir(msg) {
    if (msg.type === 'sesion') return mostrarSesion(msg.nombre);
    if (msg.type === 'equipo') return mostrarEquipo(msg);
    if (msg.type === 'equipo_no_existe') return equipoInvalido('Este código QR ya no corresponde a ningún equipo del mapa.');
    if ((msg.type === 'revision_ok' || msg.type === 'revision_error') && esperando) {
      esperando(msg);
      esperando = null;
    }
  }

  function equipoInvalido(texto) {
    $('equipoNombre').textContent = 'Equipo no encontrado';
    $('formulario').style.display = 'none';
    mostrarAviso(texto);
  }

  function mostrarEquipo(equipo) {
    const tipo = TIPOS[equipo.tipo] || { nombre: equipo.tipo, icono: '' };
    document.title = `Inspección · ${equipo.nombre}`;
    $('equipoNombre').textContent = equipo.nombre;
    $('equipoTipo').textContent = `${tipo.nombre} · Piso ${equipo.piso}`;
    $('equipoIco').innerHTML = tipo.icono;
    items = equipo.checklist;
    respuestas = {};
    renderChecklist();
    $('formulario').classList.add('visible');
  }

  function renderChecklist() {
    const lista = $('checklist');
    lista.innerHTML = '';
    items.forEach(item => {
      const fila = document.createElement('div');
      fila.className = 'item';
      const texto = document.createElement('span');
      texto.className = 'item-texto';
      texto.textContent = item.texto;
      const botones = document.createElement('div');
      botones.className = 'item-botones';
      [['Sí', true], ['No', false]].forEach(([etiqueta, valor]) => {
        const boton = document.createElement('button');
        boton.type = 'button';
        boton.textContent = etiqueta;
        boton.className = `opcion ${valor ? 'si' : 'no'}${respuestas[item.id] === valor ? ' activa' : ''}`;
        boton.addEventListener('click', () => { respuestas[item.id] = valor; renderChecklist(); });
        botones.append(boton);
      });
      fila.append(texto, botones);
      lista.append(fila);
    });
  }

  function cargarImagen(archivo) {
    return new Promise((resolver, rechazar) => {
      const imagen = new Image();
      imagen.onload = () => resolver(imagen);
      imagen.onerror = rechazar;
      imagen.src = URL.createObjectURL(archivo);
    });
  }

  async function comprimir(archivo) {
    const imagen = await cargarImagen(archivo);
    const lienzo = document.createElement('canvas');
    let lado = 1280;
    let calidad = 0.75;
    let datos;
    do {
      const escala = Math.min(1, lado / Math.max(imagen.naturalWidth, imagen.naturalHeight));
      lienzo.width = Math.round(imagen.naturalWidth * escala);
      lienzo.height = Math.round(imagen.naturalHeight * escala);
      lienzo.getContext('2d').drawImage(imagen, 0, 0, lienzo.width, lienzo.height);
      datos = lienzo.toDataURL('image/jpeg', calidad);
      lado *= 0.8;
      calidad = Math.max(0.5, calidad - 0.1);
    } while (datos.length * 0.75 > FOTO_MAX_BYTES && lado > 320);
    URL.revokeObjectURL(imagen.src);
    return datos;
  }

  async function elegirFoto() {
    const archivo = $('foto').files[0];
    if (!archivo) return;
    $('error').textContent = '';
    try {
      const datos = await comprimir(archivo);
      foto = datos.split(',')[1];
      $('vistaFoto').src = datos;
      $('vistaFoto').classList.add('visible');
    } catch (e) {
      foto = null;
      $('error').textContent = 'No se pudo leer la foto. Toma otra.';
    }
  }

  function credenciales() {
    if (nombreSesion) return { token: leerToken() };
    return { usuario: $('usuario').value.trim(), clave: $('clave').value };
  }

  function validar(acceso) {
    if (!acceso.token && (!acceso.usuario || !acceso.clave)) return 'Escribe tu usuario y tu clave.';
    if (items.some(i => typeof respuestas[i.id] !== 'boolean')) return 'Responde Sí o No en todos los puntos.';
    if (!foto) return 'Toma una foto del equipo.';
    return '';
  }

  async function enviar(ev) {
    ev.preventDefault();
    const acceso = credenciales();
    const problema = validar(acceso);
    $('error').textContent = problema;
    if (problema) return;

    const boton = $('enviar');
    boton.disabled = true;
    boton.textContent = 'ENVIANDO…';
    try {
      await conectar();
      const respuesta = await new Promise(resolver => {
        esperando = resolver;
        ws.send(JSON.stringify({
          cmd: 'guardar_revision', zona_id: zonaId, ...acceso,
          checklist: respuestas, falla: $('falla').checked,
          comentario: $('comentario').value.trim(), foto,
        }));
      });
      if (respuesta.type === 'revision_ok') {
        guardarToken(respuesta.token);
        mostrarSesion(respuesta.nombre);
        $('clave').value = '';
        terminar(respuesta.estado);
      } else {
        if (respuesta.ingresar) mostrarSesion(null);
        $('error').textContent = respuesta.mensaje;
      }
    } catch (e) {
      $('error').textContent = 'Sin conexión con el servidor. Revisa que estés en la red del sistema.';
    }
    boton.disabled = false;
    boton.textContent = 'ENVIAR INSPECCIÓN';
  }

  function terminar(estado) {
    $('formulario').classList.remove('visible');
    $('listoTexto').textContent = `${$('equipoNombre').textContent} quedó registrado como «${ESTADOS[estado] || estado}».`;
    $('listo').classList.add('visible');
  }

  function reiniciar() {
    respuestas = {};
    foto = null;
    $('comentario').value = '';
    $('falla').checked = false;
    $('foto').value = '';
    $('vistaFoto').classList.remove('visible');
    $('listo').classList.remove('visible');
    $('formulario').classList.add('visible');
    renderChecklist();
    window.scrollTo(0, 0);
  }

  document.addEventListener('DOMContentLoaded', async () => {
    $('foto').addEventListener('change', elegirFoto);
    $('formulario').addEventListener('submit', enviar);
    $('otra').addEventListener('click', reiniciar);
    $('cambiarUsuario').addEventListener('click', cambiarUsuario);

    if (!zonaId) {
      equipoInvalido('Este enlace no trae el código del equipo. Escanea de nuevo la etiqueta QR.');
      return;
    }
    try {
      await conectar();
      ws.send(JSON.stringify({ cmd: 'info_equipo', zona_id: zonaId }));
      if (leerToken()) ws.send(JSON.stringify({ cmd: 'sesion', token: leerToken() }));
    } catch (e) {
      equipoInvalido('No hay conexión con el servidor. Revisa que el celular esté en la red del sistema.');
    }
  });
})();
