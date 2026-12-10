"""Ventana principal (Tkinter). Solo presentación: delega toda la lógica al Orquestador,
que corre en un hilo de fondo y envía eventos a una cola que la GUI consume con after()."""
import difflib
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from app.agents.orchestrator import PHASES, Orchestrator, check_services
from app.config import BASE_DIR, MAX_ROWS, MIN_ROWS, OUTPUT_DIR

MONO = ("Consolas", 10)
COLORS = {"pending": "#9aa0a6", "running": "#e8a200", "ok": "#1e8e3e", "error": "#d93025"}
AGENT_COLORS = ["#1a73e8", "#9334e6", "#e37400", "#188038", "#c5221f", "#007b83"]


class MainWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Persistencia Políglota con Agentes de IA — BD II")
        self.geometry("1350x860")
        self.minsize(1100, 700)
        self.events: queue.Queue = queue.Queue()
        self.orchestrator = Orchestrator(lambda ev, **kw: self.events.put((ev, kw)))
        self.worker: threading.Thread | None = None
        self.file_path: Path | None = None
        self.corrected_sql = ""

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Big.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))

        self._build_toolbar()
        self._build_status()
        self._build_tabs()
        self.after(100, self._poll_events)

    # ================================================================ layout
    def _build_toolbar(self):
        bar = ttk.Frame(self, padding=8)
        bar.pack(fill="x")
        ttk.Button(bar, text="📂 Cargar script .sql", command=self.load_file).pack(side="left")
        self.file_label = ttk.Label(bar, text="Ningún archivo cargado", width=26)
        self.file_label.pack(side="left", padx=8)

        ttk.Label(bar, text=f"Registros por tabla ({MIN_ROWS}-{MAX_ROWS}):").pack(side="left")
        self.rows_var = tk.StringVar(value="10")
        vcmd = (self.register(lambda s: s == "" or (s.isdigit() and len(s) <= 2)), "%P")
        self.rows_spin = ttk.Spinbox(bar, from_=MIN_ROWS, to=MAX_ROWS, width=5,
                                     textvariable=self.rows_var, validate="key", validatecommand=vcmd)
        self.rows_spin.pack(side="left", padx=(4, 12))

        self.run_btn = ttk.Button(bar, text="▶ Ejecutar flujo completo", style="Accent.TButton",
                                  command=lambda: self.start(0))
        self.run_btn.pack(side="left")

        self.phase_btn = ttk.Menubutton(bar, text="Ejecutar por fase ▾")
        menu = tk.Menu(self.phase_btn, tearoff=False)
        for i, (agent, title) in enumerate(PHASES):
            menu.add_command(label=f"Fase {i + 1}: {title}", command=lambda i=i: self.start(i, i))
        self.phase_btn["menu"] = menu
        self.phase_btn.pack(side="left", padx=8)

        ttk.Button(bar, text="🩺 Verificar contenedores", command=self.check_containers).pack(side="right")
        ttk.Button(bar, text="📁 Abrir salidas", command=self.open_outputs).pack(side="right", padx=6)

    def _build_status(self):
        frame = ttk.Frame(self, padding=(8, 0, 8, 6))
        frame.pack(fill="x")
        self.progress = ttk.Progressbar(frame, maximum=len(PHASES), mode="determinate")
        self.progress.pack(fill="x")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(4, 0))
        self.phase_labels = []
        for i, (agent, title) in enumerate(PHASES):
            lbl = tk.Label(row, text=f"● {i + 1}. {title}", fg=COLORS["pending"], font=("Segoe UI", 9))
            lbl.pack(side="left", padx=6)
            self.phase_labels.append(lbl)
        self.current_label = ttk.Label(frame, text="Listo.", font=("Segoe UI", 10, "italic"))
        self.current_label.pack(anchor="w", pady=(4, 0))

    def _build_tabs(self):
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        # 1. Script original
        f = ttk.Frame(self.tabs)
        self.original_text = ScrolledText(f, font=MONO, wrap="none", undo=True)
        self.original_text.pack(fill="both", expand=True)
        self.tabs.add(f, text="Script original")

        # 2. Consola de eventos
        f = ttk.Frame(self.tabs)
        self.console = ScrolledText(f, font=MONO, wrap="word", state="disabled", bg="#111", fg="#ddd")
        self.console.pack(fill="both", expand=True)
        for i, c in enumerate(AGENT_COLORS):
            self.console.tag_configure(f"a{i}", foreground=c, font=("Consolas", 10, "bold"))
        self.console.tag_configure("sys", foreground="#8ab4f8")
        self.tabs.add(f, text="Consola de agentes")

        # 3. Detección
        f = ttk.Frame(self.tabs, padding=10)
        self.dialect_label = ttk.Label(f, text="Dialecto: —", style="Big.TLabel")
        self.dialect_label.pack(anchor="w")
        self.score_label = ttk.Label(f, text="", font=("Segoe UI", 11))
        self.score_label.pack(anchor="w", pady=4)
        cols = ("motor", "patron", "ocurrencias", "puntos")
        self.pattern_tree = ttk.Treeview(f, columns=cols, show="headings", height=16)
        for c, w in zip(cols, (110, 480, 110, 80)):
            self.pattern_tree.heading(c, text=c.capitalize())
            self.pattern_tree.column(c, width=w, anchor="w")
        self.pattern_tree.pack(fill="both", expand=True)
        self.tabs.add(f, text="Detección de dialecto")

        # 4. SQL corregido
        f = ttk.Frame(self.tabs)
        top = ttk.Frame(f, padding=4)
        top.pack(fill="x")
        self.correction_label = ttk.Label(top, text="Sin ejecutar", font=("Segoe UI", 10, "bold"))
        self.correction_label.pack(side="left")
        ttk.Button(top, text="💾 Descargar script corregido…", command=self.save_corrected).pack(side="right")
        sub = ttk.Notebook(f)
        sub.pack(fill="both", expand=True)
        side = ttk.PanedWindow(sub, orient="horizontal")
        left, right = ttk.Frame(side), ttk.Frame(side)
        ttk.Label(left, text="Original").pack(anchor="w")
        ttk.Label(right, text="Corregido y validado").pack(anchor="w")
        self.cmp_original = ScrolledText(left, font=MONO, wrap="none")
        self.cmp_corrected = ScrolledText(right, font=MONO, wrap="none")
        self.cmp_original.pack(fill="both", expand=True)
        self.cmp_corrected.pack(fill="both", expand=True)
        side.add(left, weight=1)
        side.add(right, weight=1)
        sub.add(side, text="Lado a lado")
        self.diff_text = ScrolledText(sub, font=MONO, wrap="none")
        self.diff_text.tag_configure("add", foreground="#188038")
        self.diff_text.tag_configure("del", foreground="#c5221f")
        sub.add(self.diff_text, text="Diferencias (diff)")
        self.iter_text = ScrolledText(sub, font=MONO, wrap="word")
        sub.add(self.iter_text, text="Iteraciones de validación")
        self.tabs.add(f, text="SQL corregido")

        # 5. Esquema + poblado
        f = ttk.Frame(self.tabs, padding=6)
        cols = ("tabla", "columnas", "pk", "fk", "filas")
        self.schema_tree = ttk.Treeview(f, columns=cols, show="headings", height=10)
        for c, w, t in zip(cols, (180, 80, 180, 520, 160),
                           ("Tabla", "Columnas", "Llave primaria", "Llaves foráneas", "Filas (insertadas/solicitadas)")):
            self.schema_tree.heading(c, text=t)
            self.schema_tree.column(c, width=w, anchor="w")
        self.schema_tree.pack(fill="x")
        ttk.Label(f, text="Detalle leído de information_schema:").pack(anchor="w", pady=(8, 0))
        self.schema_text = ScrolledText(f, font=MONO, wrap="none", height=18)
        self.schema_text.pack(fill="both", expand=True)
        self.tabs.add(f, text="Esquema y poblado")

        # 6-8. NoSQL
        self.nosql_text = {}
        for key, title in (("mongo", "MongoDB"), ("cassandra", "Cassandra"), ("neo4j", "Neo4j")):
            f = ttk.Frame(self.tabs)
            t = ScrolledText(f, font=MONO, wrap="word")
            t.pack(fill="both", expand=True)
            t.insert("1.0", f"La justificación del agente {title} aparecerá aquí tras la migración.")
            self.nosql_text[key] = t
            self.tabs.add(f, text=title)

    # ============================================================== acciones
    def load_file(self):
        path = filedialog.askopenfilename(
            title="Selecciona un script SQL", initialdir=BASE_DIR / "ejemplos_sql",
            filetypes=[("Scripts SQL", "*.sql"), ("Todos", "*.*")])
        if not path:
            return
        self.file_path = Path(path)
        try:
            content = self.file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = self.file_path.read_text(encoding="latin-1")
        self.original_text.delete("1.0", "end")
        self.original_text.insert("1.0", content)
        self.file_label.config(text=self.file_path.name)
        self.tabs.select(0)

    def _rows(self) -> int | None:
        try:
            n = int(self.rows_var.get())
        except ValueError:
            n = -1
        if not MIN_ROWS <= n <= MAX_ROWS:
            messagebox.showerror("Valor inválido",
                                 f"La cantidad de registros debe estar entre {MIN_ROWS} y {MAX_ROWS}.")
            return None
        return n

    def start(self, start: int, end: int = len(PHASES) - 1):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("En ejecución", "Ya hay un flujo en ejecución.")
            return
        sql = self.original_text.get("1.0", "end").strip()
        if not sql:
            messagebox.showwarning("Sin script", "Carga un archivo .sql primero.")
            return
        rows = self._rows()
        if rows is None:
            return
        if start > 0:
            if sql != self.orchestrator.state.sql:
                messagebox.showwarning("Fases previas", "El script cambió: ejecuta desde la fase 1.")
                return
            msg = self.orchestrator.requires(start)
            if msg:
                messagebox.showwarning("Fases previas", msg)
                return
        self._set_running(True)
        for i in range(start, end + 1):
            self.phase_labels[i].config(fg=COLORS["pending"])
        self.progress["value"] = start
        self._append_console(f"\n===== Ejecución: fases {start + 1} a {end + 1}, {rows} registros/tabla =====\n", "sys")
        self.tabs.select(1)
        self.worker = threading.Thread(target=self.orchestrator.run,
                                       args=(sql, rows, start, end), daemon=True)
        self.worker.start()

    def check_containers(self):
        self.current_label.config(text="Verificando contenedores…")

        def work():
            status = check_services()
            self.events.put(("services", {"status": status}))
        threading.Thread(target=work, daemon=True).start()

    def save_corrected(self):
        if not self.corrected_sql:
            messagebox.showinfo("Sin datos", "Aún no hay un script corregido.")
            return
        default = (self.file_path.stem + "_corregido.sql") if self.file_path else "script_corregido.sql"
        path = filedialog.asksaveasfilename(defaultextension=".sql", initialfile=default,
                                            filetypes=[("Scripts SQL", "*.sql")])
        if path:
            Path(path).write_text(self.corrected_sql, encoding="utf-8")

    def open_outputs(self):
        import os
        import subprocess
        import sys
        if sys.platform.startswith("win"):
            os.startfile(OUTPUT_DIR)  # noqa: S606
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(OUTPUT_DIR)])

    def _set_running(self, running: bool):
        state = "disabled" if running else "normal"
        self.run_btn.config(state=state)
        self.phase_btn.config(state=state)

    # ============================================================== eventos
    def _poll_events(self):
        try:
            while True:
                ev, data = self.events.get_nowait()
                getattr(self, f"_on_{ev}")(**data)
        except queue.Empty:
            pass
        self.after(100, self._poll_events)

    def _append_console(self, text: str, tag: str | None = None):
        self.console.config(state="normal")
        self.console.insert("end", text, tag)
        self.console.see("end")
        self.console.config(state="disabled")

    def _on_log(self, agent: str, message: str):
        idx = next((i for i, (a, _) in enumerate(PHASES) if a == agent), 0)
        self._append_console(f"[{agent}] ", f"a{idx}")
        self._append_console(message + "\n")

    def _on_phase(self, index: int, status: str, agent: str, title: str):
        self.phase_labels[index].config(fg=COLORS[status])
        if status == "running":
            self.current_label.config(text=f"⏳ Trabajando: {agent} — {title}…")
        elif status == "ok":
            self.progress["value"] = index + 1

    def _on_done(self, ok: bool, error: str | None):
        self._set_running(False)
        if ok:
            self.current_label.config(text="✔ Flujo completado.")
        else:
            self.current_label.config(text=f"✘ Error: {error}")
            messagebox.showerror("Error en el flujo", error)

    def _on_services(self, status: dict):
        text = "\n".join(f"{k}: {v}" for k, v in status.items())
        self.current_label.config(text="Verificación de contenedores terminada.")
        self._append_console("\n[Servicios]\n" + text + "\n", "sys")
        messagebox.showinfo("Estado de los contenedores", text)

    def _on_result(self, key: str, data):
        getattr(self, f"_show_{key}")(data)

    # ----------------------------------------------------------- resultados
    def _show_detection(self, det):
        conf = {"alta": "alta", "media": "media", "baja": "baja"}[det.confidence]
        self.dialect_label.config(text=f"Dialecto: {'MySQL' if det.dialect == 'mysql' else 'PostgreSQL'}")
        txt = (f"Puntaje MySQL = {det.scores['mysql']}   |   Puntaje PostgreSQL = {det.scores['postgresql']}"
               f"   |   Confianza: {conf}")
        if det.tie_breaker:
            txt += f"\n{det.tie_breaker}"
        self.score_label.config(text=txt)
        self.pattern_tree.delete(*self.pattern_tree.get_children())
        for motor, items in det.matches.items():
            for desc, hits, pts in items:
                self.pattern_tree.insert("", "end", values=(motor, desc, hits, pts))

    def _show_correction(self, data):
        res, path = data["result"], data["path"]
        self.corrected_sql = res.corrected
        n = len(res.iterations)
        self.correction_label.config(
            text=(f"✔ Validado en {n} intento(s)" if res.valid else f"✘ No validado tras {n} intentos")
            + f" — guardado en {path}")
        for widget, content in ((self.cmp_original, res.original), (self.cmp_corrected, res.corrected)):
            widget.delete("1.0", "end")
            widget.insert("1.0", content)
        self.diff_text.delete("1.0", "end")
        diff = difflib.unified_diff(res.original.splitlines(), res.corrected.splitlines(),
                                    "original.sql", "corregido.sql", lineterm="")
        for line in diff:
            tag = "add" if line.startswith("+") else "del" if line.startswith("-") else None
            self.diff_text.insert("end", line + "\n", tag)
        self.iter_text.delete("1.0", "end")
        for it in res.iterations:
            self.iter_text.insert("end", f"--- Intento {it['intento']} ---\n{it['errores']}\n\n")

    def _show_schema(self, schema):
        self.schema_tree.delete(*self.schema_tree.get_children())
        for row in schema.summary_rows():
            self.schema_tree.insert("", "end", iid=row[0], values=(*row, "—"))
        self.schema_text.delete("1.0", "end")
        self.schema_text.insert("1.0", schema.describe())

    def _show_population(self, data):
        for t, count in data["counts"].items():
            if self.schema_tree.exists(t):
                vals = list(self.schema_tree.item(t, "values"))
                mark = "✔" if count == data["requested"] else "⚠"
                vals[4] = f"{mark} {count}/{data['requested']}"
                self.schema_tree.item(t, values=vals)
        self.schema_text.insert("end", "\n\n=== Poblado sintético (correcciones automáticas) ===\n")
        for t, st in data["stats"].items():
            fixes = ", ".join(f"{k}×{v}" for k, v in st["correcciones"].items()) or "ninguna"
            self.schema_text.insert("end", f"{t}: {st['insertados']}/{st['solicitados']} "
                                           f"en {st['intentos']} intentos — correcciones: {fixes}\n")

    def _show_mongo(self, r):
        lines = ["=== MongoDB: decisiones de modelado ===", r["justification"], "",
                 "Colecciones creadas (documentos):"]
        lines += [f"  {k}: {v}" for k, v in r["collections"].items()]
        if r["embedded"]:
            lines += ["", "Embebidos:"] + [f"  {k} → {v}" for k, v in r["embedded"].items()]
        if r["references"]:
            lines += ["", "Referencias N:M:"] + [f"  {k}: {v}" for k, v in r["references"].items()]
        lines += ["", f"Ejemplos de documentos: {OUTPUT_DIR / 'mongo_documentos_ejemplo.json'}",
                  "Verificar: mongosh -u <usuario> -p --authenticationDatabase admin  →  use poliglota; db.<coleccion>.find().pretty()"]
        self._set_text(self.nosql_text["mongo"], "\n".join(lines))

    def _show_cassandra(self, r):
        lines = ["=== Cassandra: modelo query-driven ===", r["justification"], "", "Filas por tabla:"]
        lines += [f"  {k}: {v}" for k, v in r["tables"].items()]
        lines += ["", f"Script CQL completo: {OUTPUT_DIR / 'cassandra_modelo.cql'}",
                  f"Verificar: docker exec -it poliglota_cassandra cqlsh  →  DESCRIBE KEYSPACE {r['keyspace']};"]
        self._set_text(self.nosql_text["cassandra"], "\n".join(lines))

    def _show_neo4j(self, r):
        lines = ["=== Neo4j: nodos y relaciones ===", r["justification"], "", "Nodos:"]
        lines += [f"  :{k}: {v}" for k, v in r["nodos"].items()]
        lines += ["", "Relaciones:"] + [f"  {k}: {v}" for k, v in r["relaciones"].items()]
        lines += ["", "Verificar en Neo4j Browser (http://localhost:7474):",
                  "  MATCH (n)-[r]->(m) RETURN n, r, m LIMIT 300;"]
        self._set_text(self.nosql_text["neo4j"], "\n".join(lines))

    @staticmethod
    def _set_text(widget, text):
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
