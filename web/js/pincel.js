// El pincel del retoque: se pinta encima de la imagen la zona que hay que cambiar.
// El lienzo tiene la resolución de la imagen; la máscara que se manda es su canal alfa.

const COLOR = "rgba(194, 65, 12, 1)";

export class Pincel {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.trazos = [];
    this.actual = null;
    this.tam = 40;
    canvas.style.opacity = "0.55";
    canvas.addEventListener("pointerdown", (e) => this.empezar(e));
    canvas.addEventListener("pointermove", (e) => this.mover(e));
    for (const ev of ["pointerup", "pointercancel", "pointerleave"]) canvas.addEventListener(ev, () => this.acabar());
  }

  ajustar(ancho, alto) {
    if (this.canvas.width === ancho && this.canvas.height === alto) return;
    this.canvas.width = ancho;
    this.canvas.height = alto;
    this.trazos = [];
    this.dibujar();
  }

  punto(e) {
    const r = this.canvas.getBoundingClientRect();
    const escala = this.canvas.width / r.width;
    return { x: (e.clientX - r.left) * escala, y: (e.clientY - r.top) * escala, escala };
  }

  empezar(e) {
    e.preventDefault();
    this.canvas.setPointerCapture(e.pointerId);
    const p = this.punto(e);
    this.actual = { tam: this.tam * p.escala, puntos: [p] };
    this.trazos.push(this.actual);
    this.dibujar();
  }

  mover(e) {
    if (!this.actual) return;
    this.actual.puntos.push(this.punto(e));
    this.dibujar();
  }

  acabar() {
    this.actual = null;
  }

  deshacer() {
    this.trazos.pop();
    this.dibujar();
  }

  limpiar() {
    this.trazos = [];
    this.dibujar();
  }

  hayTrazos() {
    return this.trazos.length > 0;
  }

  dibujar() {
    const c = this.ctx;
    c.clearRect(0, 0, this.canvas.width, this.canvas.height);
    c.strokeStyle = COLOR;
    c.fillStyle = COLOR;
    c.lineCap = "round";
    c.lineJoin = "round";
    for (const t of this.trazos) {
      c.lineWidth = t.tam;
      if (t.puntos.length === 1) {
        c.beginPath();
        c.arc(t.puntos[0].x, t.puntos[0].y, t.tam / 2, 0, Math.PI * 2);
        c.fill();
        continue;
      }
      c.beginPath();
      c.moveTo(t.puntos[0].x, t.puntos[0].y);
      for (const p of t.puntos.slice(1)) c.lineTo(p.x, p.y);
      c.stroke();
    }
  }

  mascara() {
    return this.canvas.toDataURL("image/png");
  }
}
