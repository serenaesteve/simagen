// Crear: el encargo (izquierda), el lienzo donde se revela la imagen y la tira de contactos.
import { $, $$, api, aviso, el, espera, leerArchivo, numero, segundos } from "./util.js";
import { estado, ir, pintarUso } from "./app.js";
import { Pincel } from "./pincel.js";

const ESTILOS = {
  ninguno: "Sin estilo", foto: "Foto", cine: "Cine", acuarela: "Acuarela", oleo: "Óleo",
  ilustracion: "Ilustración", "3d": "3D", anime: "Anime", lapiz: "Lápiz", pixel: "Píxel",
};
const FORMATOS = { cuadrado: "1:1", horizontal: "3:2", vertical: "2:3", panoramico: "16:9", retrato: "9:16" };
const IDEAS = [
  "Un faro blanco en un acantilado al atardecer, con el mar en calma",
  "Un zorro rojo durmiendo sobre la nieve en un bosque de abetos",
  "Una taza de café humeante junto a una ventana con lluvia",
  "Una calle de Valencia con naranjos y luz de mañana",
  "Un astronauta regando un pequeño huerto en la Luna",
  "Una casa de madera en un lago de montaña, reflejada en el agua",
];
const FASES = {
  cola: "En la cola", traduciendo: "Leyendo la descripción", prompt: "Leyendo la descripción",
  generando: "Revelando", paso: "Revelando", revisando: "Revisando la imagen",
};

const s = {
  preparado: false,
  modo: "texto",
  base: null,            // { id } de la galería o { dato: dataURL } subida
  actual: null,          // { imagen: ficha } o { trabajo: id }
  trabajos: new Map(),   // id → { ficha, estado, paso, total, previa, puesto, prompt }
  tira: [],              // fichas de imágenes, de la más nueva a la más vieja
  pincel: null,
  baseUrl: null,
};

// ════════════════ preparar ════════════════

export async function preparar() {
  if (s.preparado) return;
  s.preparado = true;
  const srv = estado.servidor;

  $("#estilos").replaceChildren(...srv.estilos.map((e, i) => el("label", {},
    el("input", { type: "radio", name: "estilo", value: e, checked: i === 0 }),
    el("span", {}, el("i", { style: { backgroundImage: `url(/estilos/${e}.webp)` } }), ESTILOS[e] || e))));
  $("#formatos").replaceChildren(...Object.entries(srv.formatos).map(([f, [a, b]], i) => {
    const escala = 22 / Math.max(a, b);
    return el("label", { title: FORMATOS[f] },
      el("input", { type: "radio", name: "formato", value: f, checked: i === 0 }),
      el("span", {}, el("b", { style: { width: `${a * escala}px`, height: `${b * escala}px` } }), FORMATOS[f]));
  }));
  const modelos = srv.modelos;
  $("#modelo").replaceChildren(...modelos.map((m) => el("option", { value: m.id, texto: m.nombre })));
  if (!modelos.length) {
    $("#modelo").append(el("option", { texto: "No hay modelos instalados" }));
    $("#generar").disabled = true;
  }
  $("#ideas").replaceChildren(...IDEAS.map((t) => el("button", { type: "button", texto: t.split(",")[0], onclick: () => {
    $("#descripcion").value = t;
    contarLetras();
    $("#descripcion").focus();
  } })));
  $("#a-ampliar").hidden = !srv.amplia;

  const form = $("#encargo");
  form.addEventListener("submit", (e) => { e.preventDefault(); generar(); });
  form.addEventListener("change", (e) => {
    if (e.target.name === "modo") cambiarModo(e.target.value);
    if (e.target.name === "modelo") ajustarPasos();
    estimar();
  });
  $("#descripcion").addEventListener("input", contarLetras);
  $("#descripcion").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); generar(); }
  });
  $("#pasos").addEventListener("input", () => { $("#pasos-valor").textContent = $("#pasos").value; estimar(); });
  $("#fuerza").addEventListener("input", () => { $("#fuerza-valor").textContent = `${Math.round($("#fuerza").value * 100)} %`; });
  $("#mejorar").addEventListener("click", mejorar);
  prepararPartida();
  prepararAcciones();
  prepararPincel();
  ajustarPasos();
  contarLetras();

  await Promise.all([cargarTira(), retomarTrabajos()]);
}

export function mostrar(params) {
  const id = params.get("imagen");
  if (id) {
    const ficha = s.tira.find((f) => String(f.id) === id);
    if (ficha) verImagen(ficha);
    else api(`/api/imagenes/${id}`).then(verImagen).catch((err) => aviso(err.message, true));
    history.replaceState({}, "", "/");
  }
  const accion = params.get("accion");
  if (accion && id) setTimeout(() => usarComoBase(Number(id), accion === "retocar" ? "retoque" : "imagen"), 0);
  pintarLienzo();
}

function contarLetras() {
  $("#letras").textContent = `${$("#descripcion").value.length}/500`;
}

function ajustarPasos() {
  const m = estado.servidor.modelos.find((x) => x.id === $("#modelo").value);
  if (!m) return;
  $("#ayuda-modelo").textContent = m.texto;
  const p = $("#pasos");
  p.max = m.pasos_max;
  if (Number(p.value) > m.pasos_max) p.value = m.pasos;
  $("#pasos-valor").textContent = p.value;
  estimar();
}

function estimar() {
  const modelo = s.modo === "retoque" && estado.servidor.modelos.some((m) => m.id === "sd-turbo") ? "sd-turbo" : $("#modelo").value;
  const m = estado.servidor.modelos.find((x) => x.id === modelo);
  if (!m) { $("#estimado").textContent = ""; return; }
  const porPaso = estado.servidor.medias?.[modelo] || m.por_paso;
  const [extraRapido, extraFino] = estado.servidor.extra || [9, 26];
  const fino = $("#encargo input[name=acabado]:checked")?.value === "fino";
  const n = s.modo === "retoque" ? Math.min(2, Number($("#cantidad").value) || 1) : Number($("#cantidad").value) || 1;
  const total = (porPaso * Number($("#pasos").value) + (fino ? extraFino : extraRapido)) * n;
  $("#estimado").textContent = `≈ ${segundos(total)}`;
}

// ════════════════ el modo y la imagen de partida ════════════════

function cambiarModo(modo) {
  s.modo = modo;
  $$("#encargo input[name=modo]").forEach((r) => { r.checked = r.value === modo; });
  $("#partida").hidden = modo === "texto";
  $("#campo-fuerza").hidden = modo !== "imagen";
  $("#campo-formato").hidden = modo === "retoque";
  $("#campo-modelo").hidden = modo === "retoque";     // el retoque va siempre con SD-Turbo
  $("#ayuda-retoque").hidden = modo !== "retoque";
  $("#etq-desc").textContent = { texto: "Qué quieres ver", imagen: "En qué la quieres convertir", retoque: "Qué pones en la zona pintada" }[modo];
  $("#descripcion").placeholder = {
    texto: "Un faro blanco en un acantilado al atardecer, con gaviotas y el mar en calma",
    imagen: "La misma escena pintada en acuarela, con colores suaves",
    retoque: "Un gato negro sentado",
  }[modo];
  if (modo === "retoque") $("#cantidad").value = Math.min(2, Number($("#cantidad").value));
  pintarPartida();
  pintarLienzo();
  estimar();
}

function prepararPartida() {
  const subir = $("#subir");
  subir.addEventListener("change", () => { if (subir.files[0]) ponerSubida(subir.files[0]); subir.value = ""; });
  const zona = $("#soltar");
  zona.addEventListener("dragover", (e) => { e.preventDefault(); zona.classList.add("encima"); });
  zona.addEventListener("dragleave", () => zona.classList.remove("encima"));
  zona.addEventListener("drop", (e) => {
    e.preventDefault();
    zona.classList.remove("encima");
    const f = e.dataTransfer.files[0];
    if (f) ponerSubida(f);
  });
  $("#partida-quitar").addEventListener("click", () => { s.base = null; pintarPartida(); pintarLienzo(); });
  $("#de-galeria").addEventListener("click", abrirSelector);
}

async function ponerSubida(archivo) {
  if (!/^image\/(png|jpeg|webp)$/.test(archivo.type)) return aviso("Sube un PNG, JPG o WebP.", true);
  if (archivo.size > 8 * 1024 * 1024) return aviso("La imagen pesa demasiado (8 MB como mucho).", true);
  s.base = { dato: await leerArchivo(archivo) };
  pintarPartida();
  pintarLienzo();
}

function urlBase() {
  if (!s.base) return null;
  return s.base.dato || `/api/imagenes/${s.base.id}.png`;
}

function pintarPartida() {
  const url = urlBase();
  $("#partida-vista").hidden = !url;
  $("#partida-vacia").hidden = !!url;
  if (url) $("#partida-img").src = url;
}

export function usarComoBase(id, modo) {
  s.base = { id };
  cambiarModo(modo);
  $("#descripcion").value = "";
  contarLetras();
  $("#descripcion").focus();
}

async function abrirSelector() {
  const d = $("#elegir");
  const hoja = $("#elegir-hoja");
  hoja.replaceChildren(el("li", { class: "ayuda", texto: "Cargando…" }));
  d.showModal();
  try {
    const r = await api("/api/imagenes");
    hoja.replaceChildren(...r.imagenes.filter((f) => f.modo !== "ampliada").map((f) => el("li", {},
      el("button", { type: "button", onclick: () => { s.base = { id: f.id }; d.close(); pintarPartida(); pintarLienzo(); } },
        el("img", { src: `/api/imagenes/${f.id}.webp`, alt: f.descripcion, loading: "lazy" })))));
    if (!hoja.children.length) hoja.replaceChildren(el("li", { class: "ayuda", texto: "Aún no tienes imágenes en la galería." }));
  } catch (err) { hoja.replaceChildren(el("li", { class: "error", texto: err.message })); }
}

// ════════════════ el pincel (retoque) ════════════════

function prepararPincel() {
  s.pincel = new Pincel($("#pincel"));
  $("#pincel-tam").addEventListener("input", () => { s.pincel.tam = Number($("#pincel-tam").value); });
  s.pincel.tam = Number($("#pincel-tam").value);
  $("#pincel-deshacer").addEventListener("click", () => s.pincel.deshacer());
  $("#pincel-limpiar").addEventListener("click", () => s.pincel.limpiar());
}

// ════════════════ mejorar la descripción ════════════════

async function mejorar() {
  const boton = $("#mejorar");
  const texto = $("#descripcion").value.trim();
  if (texto.length < 3) { aviso("Escribe primero una idea, aunque sea corta."); $("#descripcion").focus(); return; }
  boton.disabled = true;
  boton.classList.add("pensando");
  const original = boton.textContent;
  boton.textContent = "✦ Pensando…";
  try {
    const { trabajo } = await api("/api/mejorar", { metodo: "POST", datos: { descripcion: texto } });
    await seguir(trabajo, (ev) => {
      if (ev.tipo === "cola") boton.textContent = ev.puesto ? `✦ Espera (${ev.puesto} delante)` : "✦ Pensando…";
      if (ev.tipo === "pensando") boton.textContent = "✦ Pensando…";
      if (ev.tipo === "hecho") {
        $("#descripcion").value = ev.descripcion;
        contarLetras();
        aviso("Descripción mejorada. Retócala si quieres.");
      }
      if (ev.tipo === "rechazado") aviso(ev.motivo, true);
      if (ev.tipo === "error") aviso(ev.error, true);
    });
  } catch (err) {
    aviso(err.message, true);
  } finally {
    boton.disabled = false;
    boton.classList.remove("pensando");
    boton.textContent = original;
  }
}

// ════════════════ generar ════════════════

async function generar() {
  const form = $("#encargo");
  const error = $("#error-encargo");
  error.textContent = "";
  const f = new FormData(form);
  const datos = {
    modo: s.modo, descripcion: f.get("descripcion"), estilo: f.get("estilo"), formato: f.get("formato"),
    modelo: f.get("modelo"), cantidad: Number(f.get("cantidad")), pasos: Number(f.get("pasos")),
    semilla: f.get("semilla")?.trim() || null, acabado: f.get("acabado"),
  };
  if (s.modo !== "texto") {
    if (!s.base) { error.textContent = "Elige una imagen de partida."; return; }
    if (s.base.id) datos.origen = s.base.id; else datos.imagen_b64 = s.base.dato;
    if (s.modo === "imagen") { datos.fuerza = Number(f.get("fuerza")); datos.formato = "original"; }
    if (s.modo === "retoque") {
      if (!s.pincel.hayTrazos()) { error.textContent = "Pinta en el lienzo la zona que quieres cambiar."; return; }
      datos.mascara_b64 = s.pincel.mascara();
    }
  }
  const boton = $("#generar");
  boton.disabled = true;
  try {
    const r = await api("/api/generar", { metodo: "POST", datos });
    pintarUso(r.uso);
    nuevosTrabajos(r.trabajos);
    if (s.modo === "retoque") s.pincel.limpiar();
  } catch (err) {
    error.textContent = err.message;
    if (err.campo === "descripcion") $("#descripcion").focus();
  } finally {
    boton.disabled = false;
  }
}

function nuevosTrabajos(lista) {
  for (const t of lista) {
    s.trabajos.set(t.id, { ficha: t, estado: "cola", paso: 0, total: t.pasos, previa: null, puesto: t.puesto ?? null });
    seguirImagen(t.id);
  }
  if (lista.length) s.actual = { trabajo: lista[0].id };
  pintarTira();
  pintarLienzo();
}

async function retomarTrabajos() {
  try {
    const r = await api("/api/trabajos");
    nuevosTrabajos(r.trabajos.filter((t) => !["hecho", "error", "cancelado", "rechazado"].includes(t.estado)));
  } catch { /* sin trabajos */ }
}

// Sigue un trabajo leyendo sus eventos desde el último visto (sondeo largo).
async function seguir(id, alEvento) {
  let desde = 0;
  let fallos = 0;
  for (;;) {
    let r;
    try {
      r = await api(`/api/trabajos/${id}?desde=${desde}`);
      fallos = 0;
    } catch (err) {
      if (err.estado === 404 || err.estado === 401 || ++fallos > 20) throw err;
      await espera(2000);
      continue;
    }
    for (const ev of r.eventos) alEvento(ev);
    desde = r.desde;
    if (r.fin) return;
  }
}

async function seguirImagen(id) {
  const t = s.trabajos.get(id);
  try {
    await seguir(id, (ev) => alEventoImagen(id, ev));
  } catch (err) {
    if (t && !["hecho", "rechazado", "error", "cancelado"].includes(t.estado)) {
      t.estado = "error";
      t.error = err.estado === 404 ? "El trabajo se ha perdido (el servidor se ha reiniciado)." : err.message;
      terminar(id);
    }
  }
}

function alEventoImagen(id, ev) {
  const t = s.trabajos.get(id);
  if (!t) return;
  switch (ev.tipo) {
    case "cola": t.estado = "cola"; t.puesto = ev.puesto; break;
    case "traduciendo": t.estado = "traduciendo"; break;
    case "prompt": t.prompt = ev.prompt; break;
    case "generando": t.estado = "generando"; t.cargando = true; t.total = ev.total; t.paso = 0; break;
    case "paso":
      t.estado = "generando";
      t.cargando = false;
      t.paso = Math.max(t.paso, ev.paso);
      t.total = ev.total;
      if (ev.previa) t.previa = ev.previa;
      break;
    case "revisando": t.estado = "revisando"; t.paso = t.total; break;
    case "hecho": t.estado = "hecho"; t.imagen = ev.imagen; break;
    case "rechazado": t.estado = "rechazado"; t.error = ev.motivo; break;
    case "error": t.estado = "error"; t.error = ev.error; break;
    case "cancelado": t.estado = "cancelado"; break;
    default: break;
  }
  if (["hecho", "rechazado", "error", "cancelado"].includes(t.estado)) terminar(id);
  else { pintarFotograma(id); if (s.actual?.trabajo === id) pintarLienzo(); }
}

async function terminar(id) {
  const t = s.trabajos.get(id);
  s.trabajos.delete(id);
  const mirando = s.actual?.trabajo === id;
  if (t.estado === "hecho") {
    try {
      const ficha = await api(`/api/imagenes/${t.imagen.id}`);
      s.tira.unshift(ficha);
      if (mirando) s.actual = { imagen: ficha };
    } catch (err) { aviso(err.message, true); }
  } else {
    if (t.estado === "rechazado" || t.estado === "error") aviso(t.error, true);
    if (mirando) s.actual = siguienteActual();
    api("/api/uso").then(pintarUso).catch(() => {});
  }
  pintarTira();
  pintarLienzo();
  if (t.estado === "hecho") api("/api/estado").then((e) => { estado.servidor.medias = e.medias; estimar(); }).catch(() => {});
}

function siguienteActual() {
  const pendiente = [...s.trabajos.keys()][0];
  if (pendiente) return { trabajo: pendiente };
  return s.tira[0] ? { imagen: s.tira[0] } : null;
}

// ════════════════ el lienzo ════════════════

function verImagen(ficha) {
  s.actual = { imagen: ficha };
  pintarTira();
  pintarLienzo();
}

function pintarLienzo() {
  if (!s.preparado) return;
  const marco = $("#lienzo-marco");
  const img = $("#lienzo-img");
  const revelado = $("#revelado");
  const pincel = $("#pincel");
  const retocando = s.modo === "retoque" && s.base && !(s.actual?.trabajo);
  $("#pincel-herr").hidden = !retocando;
  pincel.hidden = !retocando;

  if (retocando) {
    const url = urlBase();
    $("#lienzo-vacio").hidden = true;
    $("#lienzo-foto").hidden = false;
    $("#ficha").hidden = true;
    revelado.hidden = true;
    marco.classList.remove("trabajando", "esperando");
    if (img.dataset.url !== url) {
      img.dataset.url = url;
      img.src = url;
      img.onload = () => s.pincel.ajustar(img.naturalWidth, img.naturalHeight);
    } else if (img.complete) s.pincel.ajustar(img.naturalWidth, img.naturalHeight);
    return;
  }

  if (!s.actual) {
    $("#lienzo-vacio").hidden = false;
    $("#lienzo-foto").hidden = true;
    $("#ficha").hidden = true;
    return;
  }
  $("#lienzo-vacio").hidden = true;
  $("#lienzo-foto").hidden = false;

  if (s.actual.trabajo) {
    const t = s.trabajos.get(s.actual.trabajo);
    if (!t) { s.actual = siguienteActual(); return pintarLienzo(); }
    $("#ficha").hidden = true;
    revelado.hidden = false;
    marco.style.setProperty("--proporcion", `${t.ficha.ancho} / ${t.ficha.alto}`);
    marco.style.setProperty("--ancho", `${Math.min(t.ficha.ancho, 1024)}px`);
    marco.style.setProperty("--desenfoque", `${(2 + 12 * (1 - t.paso / Math.max(1, t.total))).toFixed(1)}px`);
    marco.classList.add("trabajando");
    marco.classList.toggle("esperando", !t.previa);
    if (t.previa && img.dataset.url !== t.previa) { img.dataset.url = t.previa; img.src = t.previa; }
    if (!t.previa) { img.removeAttribute("src"); img.dataset.url = ""; }
    let fase = FASES[t.estado] || "Preparando";
    if (t.estado === "cola") fase = t.puesto ? `En la cola · ${t.puesto === 1 ? "1 trabajo" : `${t.puesto} trabajos`} delante` : "Empieza ahora";
    if (t.estado === "generando" && t.cargando) fase = "Preparando el modelo";
    if (t.ficha.modo === "ampliada" && t.estado === "generando") fase = "Ampliando ×4";
    $("#fase").textContent = fase;
    $("#fase-pasos").textContent = t.estado === "generando" && !t.cargando && t.ficha.modo !== "ampliada"
      ? `paso ${Math.min(t.paso + 1, t.total)}/${t.total}` : "";
    const avance = t.estado === "cola" ? 0 : t.estado === "traduciendo" ? 4 : t.cargando ? 9 : t.estado === "revisando" ? 100
      : 10 + (88 * t.paso) / Math.max(1, t.total);
    $("#fase-barra").style.width = `${avance}%`;
    return;
  }

  const f = s.actual.imagen;
  revelado.hidden = true;
  marco.classList.remove("trabajando", "esperando");
  const url = `/api/imagenes/${f.id}.png`;
  if (img.dataset.url !== url) { img.dataset.url = url; img.src = url; }
  img.alt = f.descripcion;
  pintarFicha(f);
}

const MODOS = { texto: "creada", imagen: "transformada", retoque: "retocada", ampliada: "ampliada ×4" };

function pintarFicha(f) {
  $("#ficha").hidden = false;
  $("#ficha-desc").textContent = f.descripcion || "Sin descripción";
  $("#ficha-prompt").textContent = f.prompt || "—";
  $(".ficha-prompt").hidden = !f.prompt;
  const partes = [`n.º ${numero(f.id)}`, MODOS[f.modo], modeloNombre(f.modelo), `${f.ancho}×${f.alto}`];
  if (f.semilla !== null && f.semilla !== undefined && f.modo !== "ampliada") partes.push(`semilla ${f.semilla}`);
  if (f.fino) partes.push("acabado fino");
  if (f.segundos) partes.push(segundos(f.segundos));
  $("#ficha-datos").textContent = partes.filter(Boolean).join(" · ");
  $("#a-descargar").href = `/api/imagenes/${f.id}.png?descargar=1`;
  $("#a-favorita").setAttribute("aria-pressed", String(f.favorita));
  $("#a-favorita").textContent = f.favorita ? "★ Favorita" : "☆ Favorita";
  const ampliada = f.modo === "ampliada" || f.ancho > 1024;
  $("#a-ampliar").hidden = !estado.servidor.amplia || ampliada;
  $("#a-transformar").hidden = ampliada;
  $("#a-retocar").hidden = ampliada;
  $("#a-variar").hidden = f.modo !== "texto";
}

function modeloNombre(id) {
  return estado.servidor.modelos.find((m) => m.id === id)?.nombre || id;
}

function prepararAcciones() {
  const actual = () => s.actual?.imagen;
  $("#a-favorita").addEventListener("click", async () => {
    const f = actual();
    try {
      const nueva = await api(`/api/imagenes/${f.id}`, { metodo: "PUT", datos: { favorita: !f.favorita } });
      Object.assign(f, nueva);
      pintarFicha(f);
    } catch (err) { aviso(err.message, true); }
  });
  $("#a-variar").addEventListener("click", async () => {
    const f = actual();
    try {
      const r = await api("/api/generar", { metodo: "POST", datos: {
        modo: "texto", descripcion: f.descripcion, estilo: f.estilo, formato: f.formato,
        modelo: f.modelo, pasos: f.pasos, acabado: f.fino ? "fino" : "rapido", cantidad: 1 } });
      pintarUso(r.uso);
      nuevosTrabajos(r.trabajos);
    } catch (err) { aviso(err.message, true); }
  });
  $("#a-transformar").addEventListener("click", () => usarComoBase(actual().id, "imagen"));
  $("#a-retocar").addEventListener("click", () => usarComoBase(actual().id, "retoque"));
  $("#a-ampliar").addEventListener("click", async () => {
    try {
      const r = await api(`/api/imagenes/${actual().id}/ampliar`, { metodo: "POST" });
      pintarUso(r.uso);
      nuevosTrabajos(r.trabajos);
    } catch (err) { aviso(err.message, true); }
  });
  $("#a-reusar").addEventListener("click", () => {
    const f = actual();
    cambiarModo("texto");
    $("#descripcion").value = f.descripcion;
    contarLetras();
    const marcar = (nombre, valor) => { const r = $(`#encargo input[name=${nombre}][value="${valor}"]`); if (r) r.checked = true; };
    marcar("estilo", f.estilo);
    marcar("formato", f.formato);
    if ([...$("#modelo").options].some((o) => o.value === f.modelo)) $("#modelo").value = f.modelo;
    ajustarPasos();
    if (f.pasos) { $("#pasos").value = f.pasos; $("#pasos-valor").textContent = f.pasos; }
    $("#semilla").value = f.semilla ?? "";
    marcar("acabado", f.fino ? "fino" : "rapido");
    if (f.semilla !== null && f.semilla !== undefined) $(".avanzado").open = true;
    estimar();
    aviso("Ajustes copiados. Con la misma semilla saldrá la misma imagen.");
  });
  $("#a-borrar").addEventListener("click", async () => {
    const f = actual();
    if (!confirm("¿Borrar esta imagen? No se puede deshacer.")) return;
    try {
      await api(`/api/imagenes/${f.id}`, { metodo: "DELETE" });
      s.tira = s.tira.filter((x) => x.id !== f.id);
      s.actual = s.tira[0] ? { imagen: s.tira[0] } : null;
      pintarTira();
      pintarLienzo();
    } catch (err) { aviso(err.message, true); }
  });
}

// ════════════════ la tira de contactos ════════════════

async function cargarTira() {
  try {
    const r = await api("/api/imagenes");
    s.tira = r.imagenes;
    if (!s.actual && s.tira[0]) s.actual = { imagen: s.tira[0] };
  } catch (err) { aviso(err.message, true); }
  pintarTira();
  pintarLienzo();
}

export function quitarDeTira(ids) {
  s.tira = s.tira.filter((f) => !ids.includes(f.id));
  if (s.actual?.imagen && ids.includes(s.actual.imagen.id)) s.actual = s.tira[0] ? { imagen: s.tira[0] } : null;
  pintarTira();
}

function fotogramaTrabajo(id, t) {
  const dentro = t.estado === "cola" ? (t.puesto ? `cola ${t.puesto}` : "ahora") : t.estado === "traduciendo" ? "leyendo" : "";
  const nodo = el("li", {},
    el("button", { type: "button", class: `fotograma pendiente${t.estado !== "cola" ? " marcha" : ""}`, "data-trabajo": id,
      "aria-current": String(s.actual?.trabajo === id), title: t.ficha.descripcion,
      onclick: () => { s.actual = { trabajo: id }; pintarTira(); pintarLienzo(); } },
    el("span", { class: "fotograma-img", style: t.previa ? { backgroundImage: `url(${t.previa})`, borderStyle: "solid" } : {} }, t.previa ? "" : dentro),
    el("span", { class: "fotograma-num", texto: t.estado === "cola" ? "en cola" : "revelando" })));
  const img = $(".fotograma-img", nodo);
  img.style.setProperty("--avance", `${(100 * t.paso) / Math.max(1, t.total)}%`);
  return nodo;
}

function pintarFotograma(id) {
  const viejo = $(`#tira [data-trabajo="${id}"]`)?.parentElement;
  const t = s.trabajos.get(id);
  if (viejo && t) viejo.replaceWith(fotogramaTrabajo(id, t));
  else pintarTira();
  pintarCola();
}

function pintarCola() {
  const n = s.trabajos.size;
  $("#tira-cola").textContent = n ? `${n} ${n === 1 ? "imagen" : "imágenes"} en marcha` : "";
}

function pintarTira() {
  const trabajos = [...s.trabajos.entries()].reverse().map(([id, t]) => fotogramaTrabajo(id, t));
  const imagenes = s.tira.slice(0, 40).map((f) => el("li", {},
    el("button", { type: "button", class: "fotograma", "aria-current": String(s.actual?.imagen?.id === f.id), title: f.descripcion,
      onclick: () => verImagen(f) },
    el("span", { class: "fotograma-img", style: { backgroundImage: `url(/api/imagenes/${f.id}.webp)` } }),
    el("span", { class: "fotograma-num", texto: `${numero(f.id)}${f.favorita ? " ★" : ""}` }))));
  $("#tira").replaceChildren(...trabajos, ...imagenes);
  pintarCola();
}

export function irAImagen(id) {
  ir(`/?imagen=${id}`);
}
