// Arranque: la sesión, las vistas (Crear, Galería, Cuenta) y el contador del día.
import { $, $$, api, aviso, mostrarError } from "./util.js";
import * as crear from "./crear.js";
import * as galeria from "./galeria.js";
import * as cuenta from "./cuenta.js";

export const estado = { yo: null, servidor: null, uso: null };
const RUTAS = { "/": "crear", "/galeria": "galeria", "/cuenta": "cuenta" };

export function pintarUso(uso) {
  if (!uso) return;
  estado.uso = uso;
  $("#uso-hoy").textContent = uso.hoy;
  $("#uso-limite").textContent = uso.limite;
  $("#uso-barra").style.width = `${Math.min(100, (uso.hoy / uso.limite) * 100)}%`;
  $("#contador").classList.toggle("lleno", uso.quedan <= 0);
  $("#contador").title = uso.quedan > 0 ? `Hoy te quedan ${uso.quedan} imágenes` : "Hoy ya no quedan imágenes; mañana se renueva";
}

export function ir(ruta, { reemplazar = false } = {}) {
  const [camino, consulta] = ruta.split("?");
  if (location.pathname + location.search !== ruta) history[reemplazar ? "replaceState" : "pushState"]({}, "", ruta);
  const vista = RUTAS[camino] || "crear";
  for (const v of $$(".vista")) v.hidden = v.dataset.vista !== vista;
  for (const a of $$("[data-vista]", $(".cabecera"))) a.toggleAttribute("aria-current", a.dataset.vista === vista);
  for (const a of $$("[data-vista]", $(".cabecera"))) if (a.dataset.vista === vista) a.setAttribute("aria-current", "page");
  document.title = { crear: "simagen", galeria: "Galería · simagen", cuenta: "Tu cuenta · simagen" }[vista];
  const params = new URLSearchParams(consulta || "");
  if (vista === "crear") crear.mostrar(params);
  if (vista === "galeria") galeria.mostrar();
  if (vista === "cuenta") cuenta.mostrar();
  window.scrollTo(0, 0);
}

function mostrarAcceso(forma = "entrar") {
  $("#app").hidden = true;
  $("#acceso").hidden = false;
  for (const f of $$("#acceso form")) f.hidden = f.dataset.forma !== forma;
  for (const b of $$(".pestanas button")) b.setAttribute("aria-selected", String(b.dataset.acceso === forma));
  document.title = "simagen · imágenes con modelos locales";
}

async function entrarEnApp() {
  const r = await api("/api/yo");
  if (!r.usuario) return mostrarAcceso();
  estado.yo = r.usuario;
  pintarUso(r.uso);
  $("#avatar").textContent = iniciales(r.usuario.nombre);
  $("#acceso").hidden = true;
  $("#app").hidden = false;
  await crear.preparar();
  ir(location.pathname + location.search, { reemplazar: true });
}

const iniciales = (nombre) => nombre.trim().split(/\s+/).slice(0, 2).map((p) => p[0]).join("").toUpperCase() || "·";

function prepararAcceso() {
  for (const b of $$("[data-acceso]")) b.addEventListener("click", () => mostrarAcceso(b.dataset.acceso));
  const enviar = (form, ruta, despues) => form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const boton = $("button[type=submit]", form);
    boton.disabled = true;
    mostrarError(form, { message: "" });
    const datos = Object.fromEntries(new FormData(form));
    if (form.elements.normas) datos.normas = form.elements.normas.checked;
    try {
      const r = await api(ruta, { metodo: "POST", datos });
      form.reset();
      await despues?.(r);
      await entrarEnApp();
    } catch (err) {
      mostrarError(form, err);
    } finally {
      boton.disabled = false;
    }
  });
  enviar($("#f-entrar"), "/api/entrar");
  enviar($("#f-recuperar"), "/api/recuperar", () => aviso("Contraseña cambiada."));
  enviar($("#f-registro"), "/api/registro", (r) => enseñarRescate(r.rescate));
}

export function enseñarRescate(clave) {
  const d = $("#rescate");
  $("#rescate-clave").textContent = clave;
  d.showModal();
}

function prepararDialogos() {
  for (const d of $$("dialog")) {
    d.addEventListener("click", (e) => {
      if (e.target === d || e.target.closest("[data-cerrar]")) d.close();
    });
  }
  $("#rescate-copiar").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("#rescate-clave").textContent);
      aviso("Clave copiada.");
    } catch { aviso("No se ha podido copiar: selecciónala y cópiala a mano.", true); }
  });
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-ir]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
  e.preventDefault();
  ir(a.dataset.ir);
});
window.addEventListener("popstate", () => { if (!$("#app").hidden) ir(location.pathname + location.search, { reemplazar: true }); });
document.addEventListener("simagen:fuera", () => mostrarAcceso());

async function arrancar() {
  prepararAcceso();
  prepararDialogos();
  try {
    estado.servidor = await api("/api/estado");
    await entrarEnApp();
  } catch (err) {
    mostrarAcceso();
    aviso(err.message, true);
  }
}

arrancar();
