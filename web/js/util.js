// Utilidades: la API, avisos y poco más.

export const $ = (sel, raiz = document) => raiz.querySelector(sel);
export const $$ = (sel, raiz = document) => [...raiz.querySelectorAll(sel)];

export class ErrorApi extends Error {
  constructor(mensaje, estado, campo) { super(mensaje); this.estado = estado; this.campo = campo; }
}

export async function api(ruta, { metodo = "GET", datos } = {}) {
  const opciones = { method: metodo, headers: {}, credentials: "same-origin" };
  if (metodo !== "GET") opciones.headers["X-Simagen"] = "1";
  if (datos !== undefined) {
    opciones.headers["Content-Type"] = "application/json";
    opciones.body = JSON.stringify(datos);
  }
  let r;
  try {
    r = await fetch(ruta, opciones);
  } catch {
    throw new ErrorApi("No hay conexión con el servidor.", 0);
  }
  let cuerpo = {};
  try { cuerpo = await r.json(); } catch { /* sin cuerpo */ }
  if (!r.ok) {
    if (r.status === 401 && ruta !== "/api/entrar" && ruta !== "/api/yo") document.dispatchEvent(new CustomEvent("simagen:fuera"));
    throw new ErrorApi(cuerpo.error || "Algo ha fallado.", r.status, cuerpo.campo);
  }
  return cuerpo;
}

export function aviso(texto, mal = false) {
  const caja = $("#avisos");
  const el = document.createElement("div");
  el.className = "aviso" + (mal ? " mal" : "");
  el.textContent = texto;
  caja.append(el);
  setTimeout(() => el.remove(), mal ? 6000 : 3500);
}

export function el(etiqueta, atributos = {}, ...hijos) {
  const nodo = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(atributos)) {
    if (v === false || v === null || v === undefined) continue;
    if (k === "class") nodo.className = v;
    else if (k === "texto") nodo.textContent = v;
    else if (k.startsWith("on")) nodo.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(nodo.style, v);
    else nodo.setAttribute(k, v === true ? "" : v);
  }
  for (const h of hijos.flat()) if (h !== null && h !== undefined && h !== false) nodo.append(h);
  return nodo;
}

export const numero = (n) => String(n).padStart(3, "0");

export function segundos(s) {
  if (s === null || s === undefined) return "";
  s = Math.round(s);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}

export function fecha(texto) {
  if (!texto) return "";
  const d = new Date(String(texto).replace(" ", "T"));
  if (Number.isNaN(d.getTime())) return "";
  const hoy = new Date();
  const mismo = d.toDateString() === hoy.toDateString();
  return mismo ? d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("es-ES", { day: "numeric", month: "short" });
}

export function mostrarError(form, err) {
  const p = $("[data-error]", form);
  if (p) p.textContent = err.message || String(err);
  if (err.campo) form.elements[err.campo]?.focus();
}

export function leerArchivo(archivo) {
  return new Promise((ok, mal) => {
    const r = new FileReader();
    r.onload = () => ok(r.result);
    r.onerror = () => mal(new Error("No se ha podido leer el archivo."));
    r.readAsDataURL(archivo);
  });
}

export const espera = (ms) => new Promise((ok) => setTimeout(ok, ms));
