(() => {
  'use strict';

  const PATRON_USUARIO = /^[a-z0-9._-]{3,32}$/;
  const CLAVE_MIN = 8;

  let usuarios = [];
  let enEdicion = null;
  let esperandoGuardado = false;
  let timerAviso = null;

  const $ = id => document.getElementById(id);

  function abrirMenu(abrir) {
    $('menuUsuario').classList.toggle('visible', abrir);
    $('hdrMark').setAttribute('aria-expanded', abrir ? 'true' : 'false');
  }

  function aviso(texto, esError) {
    const caja = $('usAviso');
    caja.textContent = texto;
    caja.classList.toggle('error', !!esError);
    caja.classList.add('visible');
    clearTimeout(timerAviso);
    timerAviso = setTimeout(() => caja.classList.remove('visible'), 4000);
  }

  function dibujarLista() {
    const lista = $('usLista');
    lista.innerHTML = '';
    usuarios.forEach(u => {
      const fila = crear('div', `nm-row${u.activo ? '' : ' inactivo'}${u.id === enEdicion ? ' editing' : ''}`);
      const info = crear('div', 'nm-info');
      info.append(
        crear('div', 'nm-id', u.nombre),
        crear('div', 'nm-meta', `${u.usuario} · ${ROLES[u.rol] || u.rol} · ${u.activo ? 'Activo' : 'Desactivado'}`),
      );
      const botones = crear('div', 'nm-btns');
      const editar = crear('button', '', 'EDITAR');
      editar.addEventListener('click', () => mostrarFormulario(u));
      botones.append(editar);
      if (u.id !== sesionActual?.id) {
        const estado = crear('button', u.activo ? 'danger' : '', u.activo ? 'DESACTIVAR' : 'ACTIVAR');
        estado.addEventListener('click', () => {
          if (!enviarComando({ cmd: 'cambiar_estado_usuario', id: u.id, activo: !u.activo })) aviso('Sin conexión con el servidor.', true);
        });
        botones.append(estado);
      }
      fila.append(info, botones);
      lista.append(fila);
    });
  }

  function mostrarFormulario(u) {
    enEdicion = u ? u.id : null;
    $('usTitulo').textContent = u ? `Editar «${u.nombre}»` : 'Nuevo usuario';
    $('usNombre').value = u ? u.nombre : '';
    $('usUsuario').value = '';
    $('usUsuarioCampo').style.display = u ? 'none' : '';
    document.querySelectorAll('input[name="usRol"]').forEach(r => { r.checked = r.value === (u ? u.rol : 'operador'); });
    $('usClave').value = '';
    $('usClave').placeholder = u ? 'Sin cambios' : '';
    $('usError').textContent = '';
    $('usNuevo').style.display = 'none';
    $('usForm').classList.add('visible');
    dibujarLista();
    $('usNombre').focus();
  }

  function ocultarFormulario() {
    enEdicion = null;
    esperandoGuardado = false;
    $('usForm').classList.remove('visible');
    $('usNuevo').style.display = '';
    dibujarLista();
  }

  function validar(nombre, usuario, rol, clave) {
    if (nombre.length < 2) return 'Escribe el nombre de la persona.';
    if (enEdicion === null && !PATRON_USUARIO.test(usuario)) return 'El usuario debe tener de 3 a 32 caracteres: letras minúsculas, números, punto o guion.';
    if (!rol) return 'Elige un rol.';
    if (enEdicion === null && !clave) return 'Escribe una clave para el usuario nuevo.';
    if (clave && clave.length < CLAVE_MIN) return `La clave debe tener al menos ${CLAVE_MIN} caracteres.`;
    return '';
  }

  function guardar() {
    const nombre = $('usNombre').value.trim();
    const usuario = $('usUsuario').value.trim().toLowerCase();
    const rol = document.querySelector('input[name="usRol"]:checked')?.value;
    const clave = $('usClave').value;
    const error = $('usError');
    error.textContent = validar(nombre, usuario, rol, clave);
    if (error.textContent) return;

    const datos = enEdicion === null
      ? { cmd: 'guardar_usuario', usuario, nombre, rol, clave }
      : { cmd: 'guardar_usuario', id: enEdicion, nombre, rol, clave };
    if (!enviarComando(datos)) { error.textContent = 'Sin conexión con el servidor. Inténtalo de nuevo.'; return; }
    esperandoGuardado = true;
  }

  function validarClave(actual, nueva, repetir) {
    if (!actual) return 'Escribe tu clave actual.';
    if (nueva.length < CLAVE_MIN) return `La clave nueva debe tener al menos ${CLAVE_MIN} caracteres.`;
    if (nueva !== repetir) return 'Las dos claves nuevas no coinciden.';
    if (nueva === actual) return 'La clave nueva debe ser distinta de la actual.';
    return '';
  }

  function cambiarClave(ev) {
    ev.preventDefault();
    const actual = $('pfActual').value;
    const nueva = $('pfNueva').value;
    const error = $('pfError');
    error.textContent = validarClave(actual, nueva, $('pfRepetir').value);
    if (error.textContent) return;
    $('pfAviso').classList.remove('visible');
    if (!enviarComando({ cmd: 'cambiar_mi_clave', actual, nueva })) { error.textContent = 'Sin conexión con el servidor.'; return; }
    $('pfGuardar').disabled = true;
  }

  window.perfilRespuesta = datos => {
    $('pfGuardar').disabled = false;
    if (datos.type === 'perfil_error') {
      $('pfError').textContent = datos.mensaje;
      return;
    }
    $('pfForm').reset();
    $('pfAviso').textContent = datos.mensaje;
    $('pfAviso').classList.add('visible');
  };

  window.abrirPerfil = () => {
    if (!sesionActual) return;
    $('pfAvatar').textContent = iniciales(sesionActual.nombre);
    $('pfNombre').textContent = sesionActual.nombre;
    $('pfDetalle').textContent = `${sesionActual.usuario} · ${ROLES[sesionActual.rol] || sesionActual.rol}`;
    $('pfForm').reset();
    $('pfError').textContent = '';
    $('pfAviso').classList.remove('visible');
    $('pfGuardar').disabled = false;
    $('perfilModal').classList.add('visible');
    $('pfActual').focus();
  };
  window.cerrarPerfil = () => $('perfilModal').classList.remove('visible');

  window.usuariosRecibir = datos => {
    usuarios = datos.usuarios || [];
    const propio = usuarios.find(u => u.id === sesionActual?.id);
    if (propio) { sesionActual.nombre = propio.nombre; mostrarSesion(); }
    if (datos.aviso) aviso(datos.aviso);
    if (datos.aviso && esperandoGuardado) ocultarFormulario(); else dibujarLista();
  };

  window.usuariosError = mensaje => {
    if (esperandoGuardado) {
      esperandoGuardado = false;
      $('usError').textContent = mensaje;
    } else {
      aviso(mensaje, true);
    }
  };

  window.abrirUsuarios = () => {
    $('usuariosModal').classList.add('visible');
    ocultarFormulario();
    enviarComando({ cmd: 'listar_usuarios' });
  };
  window.cerrarUsuarios = () => $('usuariosModal').classList.remove('visible');
  window.nuevoUsuario = () => mostrarFormulario(null);
  window.guardarUsuario = guardar;
  window.ocultarFormularioUsuario = ocultarFormulario;
  window.alternarMenuUsuario = () => abrirMenu(!$('menuUsuario').classList.contains('visible'));
  window.cerrarMenuUsuario = () => abrirMenu(false);

  document.addEventListener('DOMContentLoaded', () => {
    ['usuariosModal', 'perfilModal'].forEach(id => {
      const overlay = $(id);
      overlay.addEventListener('click', ev => { if (ev.target === overlay) overlay.classList.remove('visible'); });
    });
    $('pfForm').addEventListener('submit', cambiarClave);
    $('menuUsuario').addEventListener('click', ev => { if (ev.target.closest('.mu-item')) abrirMenu(false); });
    document.addEventListener('click', ev => { if (!ev.target.closest('#hdrMark, #menuUsuario')) abrirMenu(false); });
    document.addEventListener('keydown', ev => { if (ev.key === 'Escape') abrirMenu(false); });
  });
})();
