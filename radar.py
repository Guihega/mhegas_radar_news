import feedparser
import time
import requests
import sqlite3
import logging
import re
import json
import os
import warnings
from datetime import datetime
from playwright.sync_api import sync_playwright
from openai import OpenAI

# --- CONFIGURACIÓN DE RUTAS Y SILENCIADO ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IMG_DIR = os.path.join(BASE_DIR, "screenshots")
os.makedirs(IMG_DIR, exist_ok=True)

warnings.filterwarnings("ignore", category=FutureWarning)

def adapt_datetime(dt):
    return dt.isoformat()

sqlite3.register_adapter(datetime, adapt_datetime)

# --- CORRECCIÓN QUIRÚRGICA DEL LOG (SIN QUITAR FUNCIONES) ---
# Limpiamos handlers existentes para que systemd no acumule procesos
if logging.getLogger().hasHandlers():
    logging.getLogger().handlers.clear()

logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(BASE_DIR, "radar.log"), encoding='utf-8'), 
        logging.StreamHandler()
    ]
)

# Evitar que OpenAI ensucie el log
logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

class ScreenshotGenerator:
    """Clase especializada en capturar visualmente los hallazgos con protección contra bloqueos."""
    @staticmethod
    def take_screenshot(url, filename):
        path = os.path.join(IMG_DIR, f"{filename}.png")
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox", 
                        "--disable-setuid-sandbox", 
                        "--disable-dev-shm-usage", 
                        "--disable-gpu"
                    ]
                )
                
                context = browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                
                page = context.new_page()
                page.set_default_navigation_timeout(15000)
                
                try:
                    logging.info(f"📸 Intentando capturar: {url}")
                    page.goto(url, wait_until="commit", timeout=15000)
                    time.sleep(3) 
                    page.screenshot(path=path, full_page=False, timeout=5000)
                    success = True
                except Exception as e:
                    logging.warning(f"⚠️ Captura omitida o lenta en {url}: {str(e)}")
                    success = False
                finally:
                    browser.close()
                
                return path if success else None
                
        except Exception as e:
            logging.error(f"❌ Error crítico motor Playwright: {e}")
            return None
        

class OpenAISummarizer:
    """Nuevo motor de IA utilizando OpenAI."""
    def __init__(self, api_key, model_name):
        self.client = OpenAI(api_key=api_key)
        self.model = model_name

    def summarize(self, title, category, link):
        prompt = (
            f"Actúa como Tech Influencer y Desarrollador Senior. "
            f"Analiza este recurso de '{category}': '{title}'. "
            f"Si es una herramienta, plugin o librería, explica su utilidad técnica brevemente. "
            f"Si es noticia, resume el impacto. Escribe 2 frases cortas y profesionales. "
            f"Sin asteriscos. Enlace: {link}"
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": "Eres un experto en software. Resúmenes directos y técnicos."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                max_tokens=200
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            logging.error(f"❌ Error OpenAI: {e}")
            return "Análisis técnico no disponible actualmente."

class TechRadar:
    def __init__(self, config_file="config.json"):
        self.config_path = os.path.join(BASE_DIR, config_file)
        self.load_config()
        self._init_db()
        
        self.ai = OpenAISummarizer(
            self.bot_config['openai_api_key'], 
            self.bot_config.get('openai_model', 'gpt-4o-mini')
        )
        
        logging.info(f"🚀 Radar MhegasDev Online (OpenAI Mode: {self.ai.model}).")
        self.send_telegram("📡 <b>Radar MhegasDev: Servicio Iniciado con Motor OpenAI</b>")

    def load_config(self):
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
                self.bot_config = config['bot_config']
                self.operacion = config['operacion']
                self.filtros = config['filtros']
                self.sources = config['sources']
                self.db_path = os.path.join(BASE_DIR, self.bot_config['db_name'])
                logging.info(f"⚙️ Configuración cargada. Umbral: {self.filtros['umbral_importancia']}")
        except Exception as e:
            logging.error(f"❌ Error crítico config.json: {e}")
            raise e

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS noticias 
                           (id INTEGER PRIMARY KEY AUTOINCREMENT, titulo TEXT UNIQUE, 
                           fuente TEXT, link TEXT, score INTEGER, resumen TEXT, fecha DATETIME)''')

    def cleanup_resources(self, days=3):
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM noticias WHERE fecha < date('now', '-30 days')")
            now = time.time()
            for f in os.listdir(IMG_DIR):
                f_path = os.path.join(IMG_DIR, f)
                if os.stat(f_path).st_mtime < now - (days * 86400):
                    os.remove(f_path)
            logging.info("🧹 Mantenimiento de recursos completado.")
        except Exception as e:
            logging.error(f"Error en cleanup: {e}")

    def send_telegram(self, mensaje, image_path=None):
        token = self.bot_config['token']
        chat_id = self.bot_config['chat_id']
        try:
            if image_path and os.path.exists(image_path):
                url = f"https://api.telegram.org/bot{token}/sendPhoto"
                with open(image_path, "rb") as photo:
                    r = requests.post(url, data={"chat_id": chat_id, "caption": mensaje, "parse_mode": "HTML"}, files={"photo": photo}, timeout=30)
            else:
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                r = requests.post(url, json={"chat_id": chat_id, "text": mensaje, "parse_mode": "HTML"}, timeout=20)
            return r.status_code == 200
        except Exception as e:
            logging.error(f"Fallo Telegram: {e}")
            return False

    def fetch_radar(self):
        self.load_config()
        ahora = datetime.now()
        
        print(f"\n[{ahora.strftime('%H:%M:%S')}] 📡 Iniciando escaneo de fuentes...")

        if not (self.operacion['hora_inicio'] <= ahora.hour < self.operacion['hora_fin']):
            print(f"💤 Fuera de horario operativo.")
            return

        stats = {"enviadas": 0, "omitidas": 0, "repetidas": 0}
        
        for category, url in self.sources.items():
            print(f"🔍 Revisando: {category}...")
            try:
                feed = feedparser.parse(url)
                if not feed.entries:
                    continue

                for entry in feed.entries[:8]:
                    title = re.sub(r'<[^>]*>', '', entry.title).strip()
                    
                    if self._noticia_vista(title):
                        stats["repetidas"] += 1
                        continue

                    score = sum(pts for word, pts in self.filtros['valores_keyword'].items() if word in title.lower())
                    if category in self.filtros['fuentes_premium']: score += 10
                    
                    if score < self.filtros['umbral_importancia']:
                        stats["omitidas"] += 1
                        continue

                    print(f"   🎯 Hallazgo: {title[:50]}... (Score: {score})")
                    resumen = self.ai.summarize(title, category, entry.link)
                    
                    image_path = None
                    if any(x in category.upper() for x in ["DESIGN", "HUNT", "GITHUB", "AWARDS"]) or score >= 25:
                        img_name = f"snap_{int(time.time())}"
                        image_path = ScreenshotGenerator.take_screenshot(entry.link, img_name)

                    emoji = "🔥" if score >= 25 else "🚀"
                    header = f"{emoji} <b>{category}</b> | Score: {score}"
                    cuerpo = f"{header}\n\n📌 <b>{title}</b>\n\n💡 <i>{resumen}</i>\n\n<a href='{entry.link}'>🔗 Ver recurso</a>"
                    
                    if self.send_telegram(cuerpo, image_path):
                        self._registrar_noticia(title, category, entry.link, score, resumen)
                        stats["enviadas"] += 1
                        time.sleep(2)

            except Exception as e:
                logging.error(f"Error en {category}: {e}")

        if stats["enviadas"] > 0 or stats["repetidas"] > 0:
            reporte_txt = (
                f"✅ <b>Radar Scan Finalizado</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"📤 <b>Enviadas:</b> {stats['enviadas']}\n"
                f"📉 <b>Omitidas:</b> {stats['omitidas']}\n"
                f"♻️ <b>Repetidas:</b> {stats['repetidas']}"
            )
            self.send_telegram(reporte_txt)
            logging.info(f"📊 Scan Completo - Enviadas: {stats['enviadas']}, Omitidas: {stats['omitidas']}, Repetidas: {stats['repetidas']}")
            print(f"\n{reporte_txt.replace('<b>', '').replace('</b>', '')}")

    def _noticia_vista(self, titulo):
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute('SELECT 1 FROM noticias WHERE titulo = ?', (titulo,)).fetchone() is not None

    def _registrar_noticia(self, titulo, fuente, link, score, resumen):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''INSERT OR IGNORE INTO noticias (titulo, fuente, link, score, resumen, fecha)
                            VALUES (?, ?, ?, ?, ?, ?)''', (titulo, fuente, link, score, resumen, datetime.now()))

if __name__ == "__main__":
    radar = TechRadar()
    while True:
        try:
            radar.fetch_radar()
        except Exception as e:
            logging.critical(f"💥 Error crítico: {e}")
        time.sleep(radar.bot_config['intervalo'])