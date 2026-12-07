import csv
import os
import re
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

try:
    import mysql.connector as mysql_connector
except ImportError:
    mysql_connector = None

VEHICLE_CLASSES = {2, 3, 5, 7}
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def parse_datetime(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


class ParkingStore:
    def __init__(self):
        if mysql_connector is None:
            raise RuntimeError(
                "Le connecteur MySQL manque. Installez-le avec "
                "'python -m pip install -r requirements.txt'."
            )

        self.host = os.getenv("PARKING_DB_HOST", "127.0.0.1")
        try:
            self.port = int(os.getenv("PARKING_DB_PORT", "3306"))
        except ValueError as exc:
            raise ValueError(
                "PARKING_DB_PORT doit être un nombre compris entre 1 et 65535."
            ) from exc
        if not 1 <= self.port <= 65535:
            raise ValueError("PARKING_DB_PORT doit être compris entre 1 et 65535.")
        self.user = os.getenv("PARKING_DB_USER", "root")
        self.password = os.getenv("PARKING_DB_PASSWORD", "")
        self.database = os.getenv("PARKING_DB_NAME", "parking_intelligent")
        if not re.fullmatch(r"[A-Za-z0-9_]+", self.database):
            raise ValueError("PARKING_DB_NAME ne peut contenir que lettres, chiffres et _.")

        try:
            self._create_database_if_needed()
            self.connection = mysql_connector.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                database=self.database,
                charset="utf8mb4",
                use_unicode=True,
                connection_timeout=5,
                autocommit=False,
            )
            self._initialize_schema()
        except mysql_connector.Error as exc:
            if hasattr(self, "connection"):
                self.connection.close()
            error_number = getattr(exc, "errno", None)
            if error_number in (2002, 2003, 2005):
                hint = (
                    "Le serveur ne répond pas à cette adresse. Vérifiez que MySQL "
                    "est démarré dans XAMPP et que l'hôte et le port sont corrects."
                )
            elif error_number == 1045:
                hint = "Accès refusé : vérifiez l'utilisateur et le mot de passe MySQL."
            elif error_number in (1044, 1142, 1227):
                hint = (
                    "Le compte MySQL n'a pas les droits nécessaires pour accéder à "
                    "la base ou créer les tables et index."
                )
            else:
                hint = (
                    "Vérifiez que MySQL est démarré, que les identifiants sont corrects "
                    "et que le compte peut créer la base et les tables."
                )
            raise RuntimeError(
                f"Connexion ou initialisation de MySQL/MariaDB impossible sur "
                f"{self.host}:{self.port} (base « {self.database} »).\n\n"
                f"Détail MySQL : {exc}\n\n{hint}"
            ) from exc

    def _create_database_if_needed(self):
        server = mysql_connector.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            connection_timeout=5,
        )
        try:
            cursor = server.cursor()
            try:
                cursor.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{self.database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            finally:
                cursor.close()
        finally:
            server.close()

    def _initialize_schema(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS vehicles (
                    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    plate VARCHAR(100) NOT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (id),
                    UNIQUE KEY uq_vehicles_plate (plate)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS parking_sessions (
                    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    vehicle_id BIGINT UNSIGNED NOT NULL,
                    entered_at DATETIME NOT NULL,
                    exited_at DATETIME NULL,
                    active_session_marker TINYINT
                        GENERATED ALWAYS AS (
                            CASE WHEN exited_at IS NULL THEN 1 ELSE NULL END
                        ) STORED,
                    PRIMARY KEY (id),
                    UNIQUE KEY uq_one_active_session (vehicle_id, active_session_marker),
                    KEY idx_sessions_entered_at (entered_at),
                    KEY idx_sessions_vehicle_exit (vehicle_id, exited_at),
                    KEY idx_sessions_exited_at (exited_at),
                    CONSTRAINT fk_sessions_vehicle
                        FOREIGN KEY (vehicle_id) REFERENCES vehicles(id)
                        ON UPDATE CASCADE ON DELETE RESTRICT
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    `key` VARCHAR(100) NOT NULL,
                    `value` VARCHAR(255) NOT NULL,
                    PRIMARY KEY (`key`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )
            for index_name, columns in (
                ("idx_sessions_vehicle_exit", "vehicle_id, exited_at"),
                ("idx_sessions_exited_at", "exited_at"),
            ):
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE()
                      AND TABLE_NAME = 'parking_sessions'
                      AND INDEX_NAME = %s
                    """,
                    (index_name,),
                )
                if cursor.fetchone()[0] == 0:
                    cursor.execute(
                        f"ALTER TABLE parking_sessions ADD INDEX `{index_name}` ({columns})"
                    )
            cursor.execute(
                "INSERT IGNORE INTO app_settings (`key`, `value`) VALUES ('capacity', '30')"
            )
            self.connection.commit()
        except mysql_connector.Error:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def check_in(self, plate):
        now = datetime.now().replace(microsecond=0)
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                "SELECT `value` FROM app_settings WHERE `key` = 'capacity' FOR UPDATE"
            )
            capacity_row = cursor.fetchone()
            if capacity_row is None:
                raise ValueError("La capacité du parking n'est pas configurée.")
            try:
                capacity = int(capacity_row["value"])
            except (TypeError, ValueError) as exc:
                raise ValueError("La capacité enregistrée dans la base est invalide.") from exc
            if capacity < 1:
                raise ValueError("La capacité enregistrée dans la base doit être positive.")

            cursor.execute(
                "INSERT INTO vehicles (plate) VALUES (%s) "
                "ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)",
                (plate,),
            )
            cursor.execute(
                "SELECT id FROM vehicles WHERE plate = %s FOR UPDATE", (plate,)
            )
            vehicle = cursor.fetchone()
            vehicle_id = vehicle["id"]
            cursor.execute(
                """
                SELECT id FROM parking_sessions
                WHERE vehicle_id = %s AND exited_at IS NULL
                """,
                (vehicle_id,),
            )
            active = cursor.fetchone()
            if active:
                raise ValueError(f"{plate} est déjà enregistré dans le parking.")
            cursor.execute(
                "SELECT COUNT(*) AS inside_count FROM parking_sessions "
                "WHERE exited_at IS NULL"
            )
            if cursor.fetchone()["inside_count"] >= capacity:
                raise ValueError("Le parking est complet.")
            cursor.execute(
                "INSERT INTO parking_sessions (vehicle_id, entered_at) VALUES (%s, %s)",
                (vehicle_id, now),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def check_out(self, plate):
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT sessions.id, sessions.entered_at
                FROM parking_sessions AS sessions
                JOIN vehicles ON vehicles.id = sessions.vehicle_id
                WHERE vehicles.plate = %s AND sessions.exited_at IS NULL
                ORDER BY sessions.entered_at DESC LIMIT 1
                FOR UPDATE
                """,
                (plate,),
            )
            active = cursor.fetchone()
            if active is None:
                raise ValueError(f"Aucune entrée active trouvée pour {plate}.")
            now = datetime.now().replace(microsecond=0)
            entered = parse_datetime(active["entered_at"])
            cursor.execute(
                "UPDATE parking_sessions SET exited_at = %s WHERE id = %s",
                (now, active["id"]),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()
        return now - entered

    def recent_sessions(self, search="", status="Tous"):
        query = """
            SELECT sessions.id, vehicles.plate, sessions.entered_at, sessions.exited_at
            FROM parking_sessions AS sessions
            JOIN vehicles ON vehicles.id = sessions.vehicle_id
            WHERE vehicles.plate LIKE %s
        """
        params = [f"%{search}%"]
        if status == "En cours":
            query += " AND sessions.exited_at IS NULL"
        elif status == "Terminés":
            query += " AND sessions.exited_at IS NOT NULL"
        query += " ORDER BY sessions.id DESC"
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(query, params)
            return cursor.fetchall()
        finally:
            cursor.close()

    def summary(self):
        start_of_day = datetime.combine(datetime.now().date(), datetime.min.time())
        start_of_tomorrow = start_of_day + timedelta(days=1)
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM parking_sessions
                     WHERE entered_at >= %s AND entered_at < %s) AS entered,
                    (SELECT COUNT(*) FROM parking_sessions
                     WHERE exited_at >= %s AND exited_at < %s) AS exited,
                    (SELECT COUNT(*) FROM parking_sessions
                     WHERE exited_at IS NULL) AS inside_count
                """,
                (
                    start_of_day,
                    start_of_tomorrow,
                    start_of_day,
                    start_of_tomorrow,
                ),
            )
            row = cursor.fetchone()
            return row["entered"], row["exited"], row["inside_count"]
        finally:
            cursor.close()

    def setting(self, key, default):
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute("SELECT `value` FROM app_settings WHERE `key` = %s", (key,))
            row = cursor.fetchone()
            return row["value"] if row else default
        finally:
            cursor.close()

    def save_setting(self, key, value):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO app_settings (`key`, `value`) VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)
                """,
                (key, str(value)),
            )
            self.connection.commit()
        except mysql_connector.Error:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def delete_session(self, session_id):
        cursor = self.connection.cursor()
        try:
            cursor.execute("DELETE FROM parking_sessions WHERE id = %s", (session_id,))
            if cursor.rowcount == 0:
                raise ValueError("Ce pointage n'existe plus.")
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def session(self, session_id):
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT sessions.id, vehicles.plate, sessions.entered_at, sessions.exited_at
                FROM parking_sessions AS sessions
                JOIN vehicles ON vehicles.id = sessions.vehicle_id
                WHERE sessions.id = %s
                """,
                (session_id,),
            )
            return cursor.fetchone()
        finally:
            cursor.close()

    def report(self):
        entered_today, exited_today, inside = self.summary()
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT COUNT(*) AS total,
                       COUNT(exited_at) AS completed
                FROM parking_sessions
                """
            )
            totals = cursor.fetchone()
        finally:
            cursor.close()
        return entered_today, exited_today, inside, totals["total"], totals["completed"]

    def close(self):
        self.connection.close()


def normalize_plate(value):
    value = value.translate(ARABIC_DIGITS).strip().upper()
    value = re.sub(r"\s+", " ", value)
    return value


def format_duration(duration):
    minutes = max(0, int(duration.total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min"


class CameraPanel:
    def __init__(self, parent, title, camera_index, on_plate):
        self.parent = parent
        self.camera_index = camera_index
        self.on_plate = on_plate
        self.capture = None
        self.after_id = None
        self.last_frame = None
        self.photo = None

        self.frame = tk.Frame(parent, bg="white", highlightthickness=1,
                              highlightbackground="#dce4f0")
        heading = tk.Frame(self.frame, bg="#1259c3", height=32)
        heading.pack(fill="x")
        heading.pack_propagate(False)
        tk.Label(heading, text=f"  ▣  {title}", bg="#1259c3", fg="white",
                 font=("Segoe UI", 10, "bold")).pack(side="left", pady=6)
        self.status = tk.Label(heading, text="● Hors ligne  ",
                               bg="#1259c3", fg="#d4e4ff",
                               font=("Segoe UI", 8))
        self.status.pack(side="right", pady=7)

        self.preview = tk.Label(self.frame, text="Caméra arrêtée",
                                bg="#d9e3ed", fg="#42536b",
                                font=("Segoe UI", 12), width=48, height=10)
        self.preview.pack(fill="both", expand=True, padx=7, pady=7)
        self.message = tk.Label(self.frame, text="Aucune plaque lue",
                                bg="#eef8f0", fg="#26773b",
                                anchor="w", padx=8, font=("Segoe UI", 9))
        self.message.pack(fill="x", padx=7, pady=(0, 6))

        controls = tk.Frame(self.frame, bg="white")
        controls.pack(fill="x", padx=7, pady=(0, 8))
        self.start_button = ttk.Button(
            controls, text="Démarrer caméra", command=self.start
        )
        self.start_button.pack(side="left")
        ttk.Button(controls, text="Capturer / lire", command=self.take_snapshot).pack(
            side="left", padx=5
        )
        ttk.Button(controls, text="Ouvrir une photo", command=self.open_image).pack(
            side="left"
        )
        ttk.Button(controls, text="Arrêter", command=self.stop).pack(side="right")

    def start(self):
        if self.capture is not None:
            return
        self.capture = cv2.VideoCapture(self.camera_index)
        if not self.capture.isOpened():
            self.capture.release()
            self.capture = None
            messagebox.showerror(
                "Caméra indisponible",
                f"Impossible d'ouvrir la caméra {self.camera_index}. "
                "Vérifiez qu'elle est branchée et autorisée.",
            )
            return
        self.status.config(text="● En direct", fg="#8dff9c")
        self.preview.config(text="")
        self._refresh()

    def _refresh(self):
        if self.capture is None:
            return
        ok, frame = self.capture.read()
        if not ok:
            self.stop()
            messagebox.showerror("Caméra", "La caméra ne fournit plus d'image.")
            return
        self.last_frame = frame
        self._show(frame)
        self.after_id = self.parent.after(30, self._refresh)

    def _show(self, frame):
        width = max(1, self.preview.winfo_width())
        height = max(1, self.preview.winfo_height())
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = Image.fromarray(rgb)
        image.thumbnail((width, height))
        self.photo = ImageTk.PhotoImage(image)
        self.preview.config(image=self.photo, text="")

    def take_snapshot(self):
        if self.last_frame is None:
            messagebox.showinfo("Capture", "Démarrez d'abord la caméra.")
            return
        self.analyze(self.last_frame.copy())

    def open_image(self):
        path = filedialog.askopenfilename(
            title="Choisir une photo de véhicule",
            filetypes=(("Images", "*.png *.jpg *.jpeg *.bmp"), ("Tous les fichiers", "*.*")),
        )
        if not path:
            return
        frame = cv2.imread(path)
        if frame is None:
            messagebox.showerror("Image invalide", "Impossible d'ouvrir cette image.")
            return
        self.last_frame = frame
        self.analyze(frame.copy())

    def analyze(self, frame):
        try:
            frame, plate, details = analyze_frame(frame)
        except (ImportError, RuntimeError, OSError) as exc:
            messagebox.showerror("Analyse de l'image", str(exc))
            return
        self._show(frame)
        if plate:
            self.message.config(text=f"{details} — plaque : {plate}")
            self.on_plate(plate)
            messagebox.showinfo(
                "Résultat de l'analyse",
                f"{details}\nPlaque lue : {plate}\nVérifiez-la puis validez le pointage.",
            )
        else:
            self.message.config(text=f"{details} — plaque non reconnue.")
            messagebox.showinfo(
                "Résultat",
                f"{details}\nAucune plaque lisible n'a été trouvée. Vous pouvez saisir "
                "le numéro dans le champ de pointage.",
            )

    def stop(self):
        if self.after_id is not None:
            try:
                self.parent.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        self.status.config(text="● Hors ligne", fg="#d4e4ff")
        self.preview.config(image="", text="Caméra arrêtée")
        self.photo = None
        self.last_frame = None


def locate_plate(frame):
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 11, 17, 17)
    edges = cv2.Canny(gray, 30, 200)
    contours, _ = cv2.findContours(edges, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    height, width = gray.shape
    candidates = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:80]:
        x, y, w, h = cv2.boundingRect(contour)
        ratio = w / max(h, 1)
        area_ratio = (w * h) / (width * height)
        if 2.0 <= ratio <= 6.5 and 0.001 <= area_ratio <= 0.18:
            candidates.append((w * h, (x, y, w, h)))
    if not candidates:
        return None
    return max(candidates, key=lambda candidate: candidate[0])[1]


def analyze_frame(frame):
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise ImportError(
            "La détection de véhicule nécessite ultralytics. "
            "Installez les dépendances avec : pip install -r requirements.txt"
        ) from exc

    try:
        detector = analyze_frame.detector
    except AttributeError:
        try:
            detector = YOLO("yolov8n.pt")
        except (OSError, RuntimeError) as exc:
            raise RuntimeError(
                "Impossible de charger le modèle YOLO. Vérifiez votre connexion "
                "internet au premier lancement."
            ) from exc
        analyze_frame.detector = detector

    try:
        results = detector.predict(frame, verbose=False, classes=list(VEHICLE_CLASSES))
    except (RuntimeError, OSError) as exc:
        raise RuntimeError(f"Échec de la détection du véhicule : {exc}") from exc
    vehicle_count = len(results[0].boxes)
    for box in results[0].boxes:
        x1, y1, x2, y2 = (int(value) for value in box.xyxy[0].tolist())
        cv2.rectangle(frame, (x1, y1), (x2, y2), (35, 205, 72), 2)

    vehicle_status = (
        f"{vehicle_count} véhicule(s) détecté(s)"
        if vehicle_count
        else "Aucun véhicule détecté"
    )
    plate_box = locate_plate(frame)
    if plate_box is None:
        return frame, "", vehicle_status
    x, y, w, h = plate_box
    cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 110, 255), 2)
    crop = frame[max(0, y):y + h, max(0, x):x + w]
    crop = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    _, prepared = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    try:
        import easyocr
    except ImportError as exc:
        raise ImportError(
            "La lecture OCR nécessite easyocr. "
            "Installez les dépendances avec : pip install -r requirements.txt"
        ) from exc
    try:
        reader = analyze_frame.reader
    except AttributeError:
        try:
            reader = easyocr.Reader(["ar", "en"], gpu=False)
        except (OSError, RuntimeError) as exc:
            raise RuntimeError(
                "Impossible de charger les modèles OCR EasyOCR. "
                "Vérifiez votre connexion internet au premier lancement."
            ) from exc
        analyze_frame.reader = reader

    try:
        lines = reader.readtext(prepared, detail=0, paragraph=True)
    except (RuntimeError, OSError) as exc:
        raise RuntimeError(f"Échec de la lecture OCR : {exc}") from exc
    plate = normalize_plate(" ".join(lines))
    return frame, plate, vehicle_status


class ParkingApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Parking Intelligent — Gestion & Pointage")
        self.root.geometry("1360x850")
        self.root.minsize(1020, 700)
        self.root.configure(bg="#f4f6fa")
        self.store = ParkingStore()
        self.capacity = max(1, int(self.store.setting("capacity", "30")))
        self.camera_indices = {
            "entry": max(0, int(self.store.setting("camera_entry", "0"))),
            "exit": max(0, int(self.store.setting("camera_exit", "1"))),
        }
        self.plate_var = tk.StringVar()
        self.dashboard_plate = self.plate_var
        self.search_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Tous")
        self.current_page = None
        self.pages = {}
        self.nav_buttons = {}
        self.metric_labels = {}
        self.clock_after_id = None
        self._configure_styles()
        self._build_layout()
        self.refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.show_page("Tableau de bord")
        self._update_clock()

    def _configure_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 9), padding=(11, 7))
        style.configure("Primary.TButton", background="#0f766e", foreground="white",
                        borderwidth=0, padding=(12, 8))
        style.map("Primary.TButton", background=[("active", "#115e59")])
        style.configure("Danger.TButton", background="#fff1f2", foreground="#be123c",
                        borderwidth=0, padding=(10, 7))
        style.map("Danger.TButton", background=[("active", "#ffe4e6")])
        style.configure("Treeview", rowheight=35, font=("Segoe UI", 9),
                        background="white", fieldbackground="white",
                        foreground="#273449", borderwidth=0)
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"),
                        background="#f1f5f9", foreground="#475569",
                        relief="flat", padding=(8, 9))
        style.map("Treeview", background=[("selected", "#ccfbf1")],
                  foreground=[("selected", "#134e4a")])
        style.configure("TCombobox", padding=6)

    def _build_layout(self):
        self.sidebar = tk.Frame(self.root, bg="#111c2e", width=224)
        self.sidebar.pack(side="left", fill="y")
        sidebar = self.sidebar
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="P", bg="#0f766e", fg="white", width=2,
                 height=1, font=("Segoe UI", 17, "bold")
                 ).pack(anchor="w", padx=18, pady=(23, 8))
        tk.Label(sidebar, text="PARKING", bg="#111c2e", fg="white",
                 font=("Segoe UI", 14, "bold"), anchor="w"
                 ).pack(fill="x", padx=18)
        tk.Label(sidebar, text="SMART MANAGEMENT", bg="#111c2e", fg="#8190a6",
                 font=("Segoe UI", 8, "bold"), anchor="w"
                 ).pack(fill="x", padx=18, pady=(2, 28))
        tk.Label(sidebar, text="MENU", bg="#111c2e", fg="#68778e",
                 font=("Segoe UI", 8, "bold"), anchor="w"
                 ).pack(fill="x", padx=19, pady=(0, 8))
        for label, icon in (
            ("Tableau de bord", "⌂"),
            ("Caméras", "▣"),
            ("Pointages", "◷"),
            ("Rapports", "▤"),
            ("Paramètres", "⚙"),
            ("À propos", "ⓘ"),
        ):
            button = tk.Button(
                sidebar, text=f"  {icon}    {label}", anchor="w",
                command=lambda page=label: self.show_page(page),
                bg="#111c2e", fg="#c1ccda", activebackground="#1d2b42",
                activeforeground="white", relief="flat", bd=0, cursor="hand2",
                padx=13, pady=11, font=("Segoe UI", 10),
            )
            button.pack(fill="x", padx=10, pady=2)
            self.nav_buttons[label] = button

        footer = tk.Frame(sidebar, bg="#18263b")
        footer.pack(side="bottom", fill="x", padx=12, pady=14)
        tk.Label(footer, text="●  STOCKAGE MYSQL", bg="#18263b", fg="#4ade80",
                 font=("Segoe UI", 8, "bold"), anchor="w"
                 ).pack(fill="x", padx=11, pady=(11, 3))
        tk.Label(footer, text=f"Base : {self.store.database}",
                 bg="#18263b", fg="#96a5b9", font=("Segoe UI", 8),
                 anchor="w", wraplength=175, justify="left"
                 ).pack(fill="x", padx=11, pady=(0, 11))

        content = tk.Frame(self.root, bg="#f4f6fa", padx=25, pady=18)
        content.pack(side="left", fill="both", expand=True)
        header = tk.Frame(content, bg="#f4f6fa")
        header.pack(fill="x", pady=(0, 19))
        self.page_title = tk.Label(header, text="", bg="#f4f6fa", fg="#172338",
                                   font=("Segoe UI", 21, "bold"))
        self.page_title.pack(side="left")
        self.clock_label = tk.Label(header, text="", bg="#f4f6fa", fg="#65748a",
                                    font=("Segoe UI", 9))
        self.clock_label.pack(side="right", pady=8)
        self.page_host = tk.Frame(content, bg="#f4f6fa")
        self.page_host.pack(fill="both", expand=True)
        self._build_dashboard()
        self._build_cameras()
        self._build_history()
        self._build_reports()
        self._build_settings()
        self._build_about()

    def _build_dashboard(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["Tableau de bord"] = page
        tk.Label(page, text="Vue d'ensemble du parking",
                 bg="#f4f6fa", fg="#64748b",
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(0, 15))

        metrics = tk.Frame(page, bg="#f4f6fa")
        metrics.pack(fill="x", pady=(0, 17))
        metric_specs = (
            ("inside", "Présents maintenant", "0", "#0f766e", "Véhicules dans le parking"),
            ("spaces", "Places disponibles", "0", "#059669", "Capacité restante"),
            ("entered", "Entrées aujourd'hui", "0", "#7c3aed", "Depuis minuit"),
            ("exited", "Sorties aujourd'hui", "0", "#ea580c", "Depuis minuit"),
        )
        for index, (key, title, initial, color, hint) in enumerate(metric_specs):
            card = tk.Frame(metrics, bg="white", highlightthickness=1,
                            highlightbackground="#e5eaf1")
            card.grid(row=0, column=index, sticky="nsew",
                      padx=(0 if index == 0 else 7, 0 if index == 3 else 7))
            metrics.grid_columnconfigure(index, weight=1, uniform="metrics")
            tk.Label(card, text=title, bg="white", fg="#64748b",
                     font=("Segoe UI", 9)).pack(anchor="w", padx=15, pady=(14, 3))
            value = tk.Label(card, text=initial, bg="white", fg=color,
                             font=("Segoe UI", 24, "bold"))
            value.pack(anchor="w", padx=15)
            tk.Label(card, text=hint, bg="white", fg="#94a3b8",
                     font=("Segoe UI", 8)).pack(anchor="w", padx=15, pady=(0, 13))
            self.metric_labels[key] = value

        quick = self._card(page)
        quick.pack(fill="x", pady=(0, 16))
        row = tk.Frame(quick, bg="white")
        row.pack(fill="x", padx=17, pady=14)
        labels = tk.Frame(row, bg="white")
        labels.pack(side="left", fill="x", expand=True)
        tk.Label(labels, text="Pointage rapide", bg="white", fg="#172338",
                 font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(labels, text="Saisissez une plaque pour enregistrer une entrée ou une sortie.",
                 bg="white", fg="#64748b", font=("Segoe UI", 9)
                 ).pack(anchor="w", pady=(3, 0))
        self.dashboard_plate_entry = ttk.Entry(row, textvariable=self.dashboard_plate,
                                               width=22, font=("Segoe UI", 10))
        self.dashboard_plate_entry.pack(side="left", padx=7, ipady=4)
        ttk.Button(row, text="＋  Entrée", style="Primary.TButton",
                   command=lambda: self._quick_check_in(self.dashboard_plate)
                   ).pack(side="left", padx=4)
        ttk.Button(row, text="Sortie  →",
                   command=lambda: self._quick_check_out(self.dashboard_plate)
                   ).pack(side="left", padx=(4, 0))
        self.dashboard_plate_entry.bind(
            "<Return>", lambda _event: self._quick_check_in(self.dashboard_plate)
        )

        active_card = self._card(page)
        active_card.pack(fill="both", expand=True)
        top = tk.Frame(active_card, bg="white")
        top.pack(fill="x", padx=17, pady=(14, 7))
        tk.Label(top, text="Véhicules actuellement présents", bg="white",
                 fg="#172338", font=("Segoe UI", 12, "bold")).pack(side="left")
        ttk.Button(top, text="Voir les pointages",
                   command=lambda: self.show_page("Pointages")).pack(side="right")
        columns = ("plate", "entry", "duration")
        self.active_table = ttk.Treeview(active_card, columns=columns, show="headings",
                                         height=6)
        for key, title, width in (
            ("plate", "Immatriculation", 210),
            ("entry", "Heure d'entrée", 170),
            ("duration", "Durée actuelle", 170),
        ):
            self.active_table.heading(key, text=title)
            self.active_table.column(key, width=width, anchor="w")
        self.active_table.pack(fill="both", expand=True, padx=13, pady=(0, 14))

    def _build_cameras(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["Caméras"] = page
        tk.Label(page, text="Démarrez un flux ou importez une photo pour tester la détection.",
                 bg="#f4f6fa", fg="#64748b", font=("Segoe UI", 10)
                 ).pack(anchor="w", pady=(0, 14))
        camera_row = tk.Frame(page, bg="#f4f6fa")
        camera_row.pack(fill="both", expand=True)
        self.entry_camera = CameraPanel(
            camera_row, "Caméra d'entrée", self.camera_indices["entry"],
            self._set_scanned_plate,
        )
        self.entry_camera.frame.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.exit_camera = CameraPanel(
            camera_row, "Caméra de sortie", self.camera_indices["exit"],
            self._set_scanned_plate,
        )
        self.exit_camera.frame.pack(side="left", fill="both", expand=True, padx=(8, 0))

    def _build_history(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["Pointages"] = page
        toolbar = self._card(page)
        toolbar.pack(fill="x", pady=(0, 12))
        tools = tk.Frame(toolbar, bg="white")
        tools.pack(fill="x", padx=13, pady=13)
        tk.Label(tools, text="Rechercher", bg="white", fg="#526177",
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        search_entry = ttk.Entry(tools, textvariable=self.search_var, width=25)
        search_entry.pack(side="left", padx=(8, 15), ipady=3)
        self.search_var.trace_add("write", lambda *_: self.refresh())
        tk.Label(tools, text="Statut", bg="white", fg="#526177",
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        status_filter = ttk.Combobox(
            tools, textvariable=self.status_var, width=13,
            values=("Tous", "En cours", "Terminés"), state="readonly",
        )
        status_filter.pack(side="left", padx=8)
        status_filter.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        ttk.Button(tools, text="Actualiser", command=self.refresh
                   ).pack(side="right", padx=(6, 0))
        ttk.Button(tools, text="Exporter CSV", command=self.export_csv
                   ).pack(side="right")

        self.history_card = self._card(page)
        self.history_card.pack(fill="both", expand=True)
        register = tk.Frame(self.history_card, bg="white")
        register.pack(fill="x", padx=13, pady=(13, 0))
        tk.Label(register, text="Pointage rapide", bg="white", fg="#526177",
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        self.plate_entry = ttk.Entry(register, textvariable=self.plate_var, width=22)
        self.plate_entry.pack(side="left", padx=8, ipady=3)
        ttk.Button(register, text="＋  Pointer entrée", style="Primary.TButton",
                   command=self.check_in).pack(side="left", padx=(0, 5))
        ttk.Button(register, text="Pointer sortie",
                   command=self.check_out).pack(side="left")
        columns = ("id", "date", "plate", "entry", "exit", "duration", "status")
        self.table = ttk.Treeview(self.history_card, columns=columns, show="headings")
        headings = {
            "id": "#", "date": "Date", "plate": "Immatriculation",
            "entry": "Entrée", "exit": "Sortie", "duration": "Durée",
            "status": "Statut",
        }
        widths = {"id": 48, "date": 105, "plate": 180, "entry": 90,
                  "exit": 90, "duration": 100, "status": 95}
        for key in columns:
            self.table.heading(key, text=headings[key])
            self.table.column(key, width=widths[key], anchor="center",
                              stretch=key in ("plate", "date"))
        self.table.pack(fill="both", expand=True, padx=13, pady=(13, 8))
        self.table.tag_configure("active", foreground="#b45309")
        self.table.tag_configure("done", foreground="#15803d")
        self.table.bind("<Double-1>", lambda _event: self.show_selected_details())
        actions = tk.Frame(self.history_card, bg="white")
        actions.pack(fill="x", padx=13, pady=(0, 13))
        ttk.Button(actions, text="Détails", command=self.show_selected_details
                   ).pack(side="left")
        ttk.Button(actions, text="Pointer la sortie sélectionnée",
                   command=self.checkout_selected).pack(side="left", padx=7)
        ttk.Button(actions, text="Supprimer le pointage", style="Danger.TButton",
                   command=self.delete_selected).pack(side="right")

    def _build_reports(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["Rapports"] = page
        tk.Label(page, text="Résumé de l'activité et export des pointages.",
                 bg="#f4f6fa", fg="#64748b", font=("Segoe UI", 10)
                 ).pack(anchor="w", pady=(0, 15))
        cards = tk.Frame(page, bg="#f4f6fa")
        cards.pack(fill="x", pady=(0, 17))
        for index, (key, title, color) in enumerate((
            ("report_total", "Pointages enregistrés", "#0f766e"),
            ("report_completed", "Sessions terminées", "#059669"),
            ("report_occupancy", "Véhicules présents", "#7c3aed"),
        )):
            card = self._card(cards)
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 12))
            cards.grid_columnconfigure(index, weight=1, uniform="reports")
            tk.Label(card, text=title, bg="white", fg="#64748b",
                     font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(16, 5))
            label = tk.Label(card, text="0", bg="white", fg=color,
                             font=("Segoe UI", 25, "bold"))
            label.pack(anchor="w", padx=16, pady=(0, 16))
            self.metric_labels[key] = label
        today_card = self._card(page)
        today_card.pack(fill="x", pady=(0, 16))
        tk.Label(today_card, text="Activité du jour", bg="white", fg="#172338",
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=17, pady=(14, 4))
        self.today_report = tk.Label(today_card, text="", bg="white", fg="#526177",
                                     font=("Segoe UI", 10), anchor="w")
        self.today_report.pack(fill="x", padx=17, pady=(2, 15))
        export_card = self._card(page)
        export_card.pack(fill="x")
        tk.Label(export_card, text="Exporter vos données", bg="white", fg="#172338",
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=17, pady=(15, 4))
        tk.Label(export_card, text="Téléchargez l'historique complet au format CSV, compatible avec Excel.",
                 bg="white", fg="#64748b", font=("Segoe UI", 9)
                 ).pack(anchor="w", padx=17, pady=(0, 12))
        ttk.Button(export_card, text="Exporter l'historique en CSV",
                   style="Primary.TButton", command=self.export_csv
                   ).pack(anchor="w", padx=17, pady=(0, 15))

    def _build_settings(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["Paramètres"] = page
        tk.Label(page, text="Configurez la capacité et les caméras utilisées par le poste.",
                 bg="#f4f6fa", fg="#64748b", font=("Segoe UI", 10)
                 ).pack(anchor="w", pady=(0, 15))
        card = self._card(page)
        card.pack(fill="x")
        form = tk.Frame(card, bg="white")
        form.pack(fill="x", padx=20, pady=20)
        tk.Label(form, text="Capacité totale", bg="white", fg="#334155",
                 font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w", pady=10)
        self.capacity_var = tk.StringVar(value=str(self.capacity))
        ttk.Spinbox(form, from_=1, to=10000, textvariable=self.capacity_var,
                    width=15).grid(row=0, column=1, sticky="w", padx=24, pady=10)
        tk.Label(form, text="Index caméra entrée", bg="white", fg="#334155",
                 font=("Segoe UI", 10, "bold")).grid(row=1, column=0, sticky="w", pady=10)
        self.entry_camera_var = tk.StringVar(value=str(self.camera_indices["entry"]))
        ttk.Spinbox(form, from_=0, to=20, textvariable=self.entry_camera_var,
                    width=15).grid(row=1, column=1, sticky="w", padx=24, pady=10)
        tk.Label(form, text="Index caméra sortie", bg="white", fg="#334155",
                 font=("Segoe UI", 10, "bold")).grid(row=2, column=0, sticky="w", pady=10)
        self.exit_camera_var = tk.StringVar(value=str(self.camera_indices["exit"]))
        ttk.Spinbox(form, from_=0, to=20, textvariable=self.exit_camera_var,
                    width=15).grid(row=2, column=1, sticky="w", padx=24, pady=10)
        ttk.Button(form, text="Enregistrer les paramètres",
                   style="Primary.TButton", command=self.save_settings
                   ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(17, 0))
        note = tk.Label(
            card,
            text="Les nouveaux indices caméra s'appliquent au prochain démarrage du flux.",
            bg="white", fg="#64748b", font=("Segoe UI", 9), anchor="w",
        )
        note.pack(fill="x", padx=20, pady=(0, 18))

    def _build_about(self):
        page = tk.Frame(self.page_host, bg="#f4f6fa")
        self.pages["À propos"] = page
        card = self._card(page)
        card.pack(fill="x")
        tk.Label(card, text="Parking Intelligent", bg="white", fg="#172338",
                 font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=20, pady=(20, 7))
        tk.Label(
            card,
            text=("Application locale de gestion des entrées et sorties. "
                  "Les pointages sont stockés dans MySQL/MariaDB via XAMPP. "
                  "Les caméras et l'OCR nécessitent l'installation de leurs dépendances."),
            bg="white", fg="#526177", font=("Segoe UI", 10),
            justify="left", wraplength=650,
        ).pack(anchor="w", padx=20, pady=(0, 20))

    @staticmethod
    def _card(parent):
        return tk.Frame(parent, bg="white", highlightthickness=1,
                        highlightbackground="#e5eaf1")

    def show_page(self, name):
        if self.current_page:
            self.pages[self.current_page].pack_forget()
        self.current_page = name
        self.pages[name].pack(fill="both", expand=True)
        self.page_title.config(text=name)
        for page, button in self.nav_buttons.items():
            active = page == name
            button.config(
                bg="#0f766e" if active else "#111c2e",
                fg="white" if active else "#c1ccda",
                activebackground="#115e59" if active else "#1d2b42",
            )
        if name == "Pointages":
            self.refresh()

    def _update_clock(self):
        self.clock_label.config(text=datetime.now().strftime("%d/%m/%Y  ·  %H:%M:%S"))
        self.clock_after_id = self.root.after(1000, self._update_clock)

    def _set_scanned_plate(self, plate):
        self.plate_var.set(plate)
        self.dashboard_plate.set(plate)
        self.show_page("Pointages")
        self.plate_entry.focus_set()

    def _quick_check_in(self, plate_var):
        self.plate_var.set(plate_var.get())
        self.check_in()
        if not self.plate_var.get():
            plate_var.set("")

    def _quick_check_out(self, plate_var):
        self.plate_var.set(plate_var.get())
        self.check_out()
        if not self.plate_var.get():
            plate_var.set("")

    def save_settings(self):
        try:
            capacity = int(self.capacity_var.get())
            entry_index = int(self.entry_camera_var.get())
            exit_index = int(self.exit_camera_var.get())
            if capacity < 1 or entry_index < 0 or exit_index < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Paramètres invalides",
                "La capacité doit être supérieure à zéro et les index caméra "
                "doivent être des entiers positifs.",
            )
            return
        try:
            self.store.save_setting("capacity", capacity)
            self.store.save_setting("camera_entry", entry_index)
            self.store.save_setting("camera_exit", exit_index)
        except mysql_connector.Error as exc:
            messagebox.showerror("Enregistrement impossible", str(exc))
            return
        self.capacity = capacity
        self.camera_indices = {"entry": entry_index, "exit": exit_index}
        self.entry_camera.camera_index = entry_index
        self.exit_camera.camera_index = exit_index
        self.refresh()
        messagebox.showinfo("Paramètres enregistrés", "Vos paramètres ont été enregistrés.")

    def _selected_session(self):
        selection = self.table.selection()
        if not selection:
            messagebox.showwarning("Aucun pointage sélectionné",
                                   "Sélectionnez une ligne dans le tableau.")
            return None
        try:
            return self.store.session(int(self.table.item(selection[0], "values")[0]))
        except (IndexError, ValueError, mysql_connector.Error) as exc:
            messagebox.showerror("Lecture du pointage", str(exc))
            return None

    def show_selected_details(self):
        row = self._selected_session()
        if row is None:
            return
        entered = parse_datetime(row["entered_at"])
        exited = parse_datetime(row["exited_at"]) if row["exited_at"] else None
        duration = format_duration((exited or datetime.now()) - entered)
        messagebox.showinfo(
            f"Pointage #{row['id']}",
            f"Plaque : {row['plate']}\n"
            f"Entrée : {entered.strftime('%d/%m/%Y à %H:%M:%S')}\n"
            f"Sortie : {exited.strftime('%d/%m/%Y à %H:%M:%S') if exited else 'En cours'}\n"
            f"Durée : {duration}",
        )

    def checkout_selected(self):
        row = self._selected_session()
        if row is None:
            return
        if row["exited_at"]:
            messagebox.showinfo("Session terminée", "Ce véhicule a déjà quitté le parking.")
            return
        self.plate_var.set(row["plate"])
        self.check_out()

    def delete_selected(self):
        row = self._selected_session()
        if row is None:
            return
        if not messagebox.askyesno(
            "Supprimer le pointage",
            f"Supprimer définitivement le pointage #{row['id']} ({row['plate']}) ?",
        ):
            return
        try:
            self.store.delete_session(row["id"])
        except (ValueError, mysql_connector.Error) as exc:
            messagebox.showerror("Suppression impossible", str(exc))
            return
        self.refresh()

    def export_csv(self):
        path = filedialog.asksaveasfilename(
            title="Exporter les pointages",
            defaultextension=".csv",
            initialfile=f"pointages_{datetime.now():%Y%m%d}.csv",
            filetypes=(("Fichier CSV", "*.csv"),),
        )
        if not path:
            return
        try:
            rows = self.store.recent_sessions()
            with open(path, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.writer(file, delimiter=";")
                writer.writerow(("ID", "Immatriculation", "Entrée", "Sortie", "Durée", "Statut"))
                for row in rows:
                    entered = parse_datetime(row["entered_at"])
                    exited = parse_datetime(row["exited_at"]) if row["exited_at"] else None
                    writer.writerow((
                        row["id"], row["plate"], entered.strftime("%d/%m/%Y %H:%M:%S"),
                        exited.strftime("%d/%m/%Y %H:%M:%S") if exited else "",
                        format_duration((exited or datetime.now()) - entered),
                        "Terminé" if exited else "En cours",
                    ))
        except (OSError, mysql_connector.Error) as exc:
            messagebox.showerror("Export impossible", str(exc))
            return
        messagebox.showinfo("Export terminé", f"{len(rows)} pointage(s) exporté(s) :\n{path}")

    def check_in(self):
        plate = normalize_plate(self.plate_var.get())
        if not plate:
            messagebox.showwarning("Plaque manquante", "Saisissez ou lisez une plaque.")
            return
        if self.store.summary()[2] >= self.capacity:
            messagebox.showwarning("Parking complet", "Aucune place disponible.")
            return
        try:
            self.store.check_in(plate)
        except (ValueError, mysql_connector.Error) as exc:
            messagebox.showerror("Pointage d'entrée", str(exc))
            return
        self.plate_var.set("")
        self.refresh()
        self.dashboard_plate.set("")
        messagebox.showinfo(
            "Entrée enregistrée",
            f"Entrée enregistrée pour {plate} à {datetime.now():%H:%M:%S}.",
        )

    def check_out(self):
        plate = normalize_plate(self.plate_var.get())
        if not plate:
            messagebox.showwarning("Plaque manquante", "Saisissez ou lisez une plaque.")
            return
        try:
            duration = self.store.check_out(plate)
        except (ValueError, mysql_connector.Error) as exc:
            messagebox.showerror("Pointage de sortie", str(exc))
            return
        self.plate_var.set("")
        self.refresh()
        self.dashboard_plate.set("")
        messagebox.showinfo(
            "Sortie enregistrée",
            f"Sortie enregistrée pour {plate}.\nDurée : {format_duration(duration)}",
        )

    def refresh(self):
        if not hasattr(self, "table"):
            return
        for item in self.table.get_children():
            self.table.delete(item)
        rows = self.store.recent_sessions(self.search_var.get(), self.status_var.get())
        for row in rows:
            entered = parse_datetime(row["entered_at"])
            exited = parse_datetime(row["exited_at"]) if row["exited_at"] else None
            duration = format_duration((exited or datetime.now()) - entered)
            self.table.insert(
                "", "end",
                values=(
                    row["id"], entered.strftime("%d/%m/%Y"), row["plate"],
                    entered.strftime("%H:%M:%S"),
                    exited.strftime("%H:%M:%S") if exited else "—",
                    duration, "Terminé" if exited else "En cours",
                ),
                tags=("done" if exited else "active",),
            )
        entered, exited, inside = self.store.summary()
        self.metric_labels["inside"].config(text=str(inside))
        self.metric_labels["spaces"].config(text=str(max(0, self.capacity - inside)))
        self.metric_labels["entered"].config(text=str(entered))
        self.metric_labels["exited"].config(text=str(exited))
        total, completed = self.store.report()[3:]
        self.metric_labels["report_total"].config(text=str(total))
        self.metric_labels["report_completed"].config(text=str(completed))
        self.metric_labels["report_occupancy"].config(text=str(inside))
        self.today_report.config(
            text=f"{entered} entrée(s) aujourd'hui     ·     {exited} sortie(s) aujourd'hui"
        )
        for item in self.active_table.get_children():
            self.active_table.delete(item)
        for row in self.store.recent_sessions(status="En cours"):
            entered_at = parse_datetime(row["entered_at"])
            self.active_table.insert(
                "", "end",
                values=(
                    row["plate"], entered_at.strftime("%H:%M:%S"),
                    format_duration(datetime.now() - entered_at),
                ),
            )

    def close(self):
        if self.clock_after_id is not None:
            self.root.after_cancel(self.clock_after_id)
        self.entry_camera.stop()
        self.exit_camera.stop()
        self.store.close()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    try:
        app = ParkingApp(root)
    except (RuntimeError, ValueError) as exc:
        messagebox.showerror("Démarrage impossible", str(exc))
        root.destroy()
    else:
        root.mainloop()
