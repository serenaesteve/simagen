// Tu cuenta: nombre, contraseña, clave de recuperación, exportar y borrar.
import { $, api, aviso, mostrarError } from "./util.js";
import { enseñarRescate, estado } from "./app.js";

let preparada = false;

function enviar(form, accion) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const boton = form.querySelector("button[type=submit]");
    boton.disabled = true;
    mostrarError(form, { message: "" });
    try {
      await accion(Object.fromEntries(new FormData(form)));
    } catch (err) {
      mostrarError(form, err);
      if (!form.querySelector("[data-error]")) aviso(err.message, true);
    } finally {
      boton.disabled = false;
    }
  });
}

function preparar() {
  if (preparada) return;
  preparada = true;
  enviar($("#f-nombre"), async (d) => {
    await api("/api/yo", { metodo: "PUT", datos: { nombre: d.nombre } });
    estado.yo.nombre = d.nombre;
    aviso("Nombre guardado.");
  });
  enviar($("#f-contrasena"), async (d) => {
    await api("/api/yo", { metodo: "PUT", datos: d });
    $("#f-contrasena").reset();
    aviso("Contraseña cambiada. Las demás sesiones se han cerrado.");
  });
  enviar($("#f-rescate"), async (d) => {
    const r = await api("/api/yo", { metodo: "PUT", datos: { actual: d.actual, rescate_nueva: true } });
    $("#f-rescate").reset();
    enseñarRescate(r.rescate);
  });
  enviar($("#f-borrar"), async (d) => {
    if (!confirm("Se borrarán tu cuenta y todas tus imágenes. No se puede deshacer. ¿Seguir?")) return;
    await api("/api/yo", { metodo: "DELETE", datos: { contrasena: d.contrasena } });
    location.href = "/";
  });
  $("#salir").addEventListener("click", async () => {
    await api("/api/salir", { metodo: "POST" }).catch(() => {});
    location.href = "/";
  });
}

export async function mostrar() {
  preparar();
  $("#f-nombre").elements.nombre.value = estado.yo.nombre;
  $("#cuenta-correo").textContent = `Entras con ${estado.yo.correo}.`;
  try {
    const u = await api("/api/uso");
    $("#cuenta-uso").textContent = `Hoy: ${u.hoy} de ${u.limite} imágenes · En tu galería: ${u.total}`;
  } catch { /* nada */ }
}
