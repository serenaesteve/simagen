// Galería: la hoja de contactos completa, con favoritas, búsqueda y borrado en bloque.
import { $, api, aviso, el, fecha, numero } from "./util.js";
import { ir } from "./app.js";
import { quitarDeTira } from "./crear.js";

const g = { imagenes: [], mas: false, filtro: "todas", eligiendo: false, elegidas: new Set(), preparada: false };

function preparar() {
  if (g.preparada) return;
  g.preparada = true;
  $("#gal-buscar").addEventListener("input", pintar);
  for (const r of document.querySelectorAll("input[name=gal-filtro]")) {
    r.addEventListener("change", () => { g.filtro = r.value; cargar(); });
  }
  $("#gal-mas").addEventListener("click", () => cargar(true));
  $("#gal-elegir").addEventListener("click", () => modoElegir(!g.eligiendo));
  $("#gal-cancelar").addEventListener("click", () => modoElegir(false));
  $("#gal-borrar").addEventListener("click", borrar);
}

export function mostrar() {
  preparar();
  modoElegir(false);
  cargar();
}

async function cargar(seguir = false) {
  try {
    const antes = seguir && g.imagenes.length ? `&antes=${g.imagenes[g.imagenes.length - 1].id}` : "";
    const r = await api(`/api/imagenes?favoritas=${g.filtro === "favoritas" ? 1 : 0}${antes}`);
    g.imagenes = seguir ? [...g.imagenes, ...r.imagenes] : r.imagenes;
    g.mas = r.mas;
    const uso = await api("/api/uso");
    $("#gal-total").textContent = `${uso.total} ${uso.total === 1 ? "imagen" : "imágenes"}`;
  } catch (err) { aviso(err.message, true); }
  pintar();
}

function pintar() {
  const q = $("#gal-buscar").value.trim().toLowerCase();
  const lista = q ? g.imagenes.filter((f) => `${f.descripcion} ${f.prompt}`.toLowerCase().includes(q)) : g.imagenes;
  $("#hoja").classList.toggle("eligiendo", g.eligiendo);
  $("#hoja").replaceChildren(...lista.map((f) => el("li", {},
    el("button", { type: "button", "aria-pressed": g.eligiendo ? String(g.elegidas.has(f.id)) : false, title: f.descripcion,
      onclick: (e) => alPulsar(f, e.currentTarget) },
    el("img", { src: `/api/imagenes/${f.id}.webp`, alt: f.descripcion, loading: "lazy", width: 384, height: 384 })),
    el("div", { class: "hoja-pie" },
      el("span", { class: "mono", texto: `${numero(f.id)}${f.modo === "ampliada" ? " ×4" : ""}` }),
      el("span", {}, f.favorita ? el("span", { class: "estrella", texto: "★ " }) : "", fecha(f.creado_en))),
    el("p", { class: "hoja-desc", texto: f.descripcion }))));
  $("#gal-vacia").hidden = lista.length > 0;
  $("#gal-vacia").textContent = q ? "No hay imágenes con esas palabras." : g.filtro === "favoritas"
    ? "Aún no tienes favoritas: márcalas con ☆ en el lienzo." : "Aún no hay imágenes. Crea la primera.";
  $("#gal-mas").hidden = !g.mas || !!q;
}

function alPulsar(f, boton) {
  if (!g.eligiendo) return ir(`/?imagen=${f.id}`);
  if (g.elegidas.has(f.id)) g.elegidas.delete(f.id); else g.elegidas.add(f.id);
  boton.setAttribute("aria-pressed", String(g.elegidas.has(f.id)));
  $("#gal-n").textContent = `${g.elegidas.size} ${g.elegidas.size === 1 ? "elegida" : "elegidas"}`;
}

function modoElegir(si) {
  g.eligiendo = si;
  g.elegidas.clear();
  $("#gal-seleccion").hidden = !si;
  $("#gal-elegir").textContent = si ? "Terminar" : "Seleccionar";
  $("#gal-n").textContent = "0 elegidas";
  pintar();
}

async function borrar() {
  const ids = [...g.elegidas];
  if (!ids.length) return aviso("Elige primero alguna imagen.");
  if (!confirm(`¿Borrar ${ids.length} ${ids.length === 1 ? "imagen" : "imágenes"}? No se puede deshacer.`)) return;
  try {
    const r = await api("/api/imagenes/borrar", { metodo: "POST", datos: { ids } });
    aviso(`${r.borradas} ${r.borradas === 1 ? "imagen borrada" : "imágenes borradas"}.`);
    quitarDeTira(ids);
    modoElegir(false);
    cargar();
  } catch (err) { aviso(err.message, true); }
}
