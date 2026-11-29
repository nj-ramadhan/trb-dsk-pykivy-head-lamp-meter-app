import datetime
import os, sys, time
import shutil
import bisect
from collections import deque
import ssl
ssl._create_default_https_context = ssl._create_unverified_context

if getattr(sys, 'frozen', False):
    application_path = os.path.dirname(sys.executable)
    running_mode = 'Frozen/executable'
else:
    try:
        app_full_path = os.path.realpath(__file__)
        application_path = os.path.dirname(app_full_path)
        running_mode = "Non-interactive"
    except NameError:
        application_path = os.getcwd()
        running_mode = 'Interactive'
logger_name = f'app.log'
logger_dir = os.path.join(application_path, "logs")

from kivy.config import Config
Config.set('kivy', 'keyboard_mode', 'system')

from kivy.logger import Logger
from kivy.clock import Clock
from kivy.properties import StringProperty
import hashlib, threading
from kivy.lang import Builder
from kivy.core.window import Window
from kivy.core.text import LabelBase
from kivy.uix.screenmanager import ScreenManager
from kivymd.font_definitions import theme_font_styles
from kivymd.uix.screen import MDScreen
from kivymd.uix.label import MDLabel
from kivymd.uix.card import MDCard
from kivymd.uix.textfield import MDTextField
from kivy.metrics import dp
from kivymd.toast import toast
from kivymd.app import MDApp
import numpy as np
import configparser, mysql.connector
from fpdf import FPDF
from kivy.logger import Logger
from kivy.clock import Clock
from kivy.graphics.texture import Texture
import cv2

dt_id_user = 0
dt_user = ""
dt_foto_user = ""

colors = {
    "Red"   : {"A200": "#FF2A2A","A500": "#FF8080","A700": "#FFD5D5",},
    "Gray"  : {"200": "#CCCCCC","500": "#ECECEC","700": "#F9F9F9",},
    "Blue"  : {"200": "#4471C4","500": "#5885D8","700": "#6C99EC",},
    "Green" : {"200": "#2CA02C","500": "#2DB97F", "700": "#D5FFD5",},
    "Yellow": {"200": "#ffD42A","500": "#ffE680","700": "#fff6D5",},
    "Light" : {"StatusBar": "E0E0E0","AppBar": "#202020","Background": "#EEEEEE","CardsDialogs": "#FFFFFF","FlatButtonDown": "#CCCCCC",},
    "Dark"  : {"StatusBar": "101010","AppBar": "#E0E0E0","Background": "#111111","CardsDialogs": "#222222","FlatButtonDown": "#DDDDDD",},
}

config_name = 'config.ini'
# Template config ikut terpasang di samping .exe (folder instalasi, mis. Program Files).
# Folder itu tidak bisa ditulis user biasa, jadi config yang dipakai & diubah saat aplikasi
# berjalan (kalibrasi candela, exposure) disimpan di %LOCALAPPDATA%\VIIMS-HeadLampMeter.
# Sama seperti aplikasi Diesel Opacity Meter. Update installer tidak menimpa kalibrasi.
default_config_path = os.path.join(application_path, config_name)

user_data_dir = os.path.join(os.getenv('LOCALAPPDATA') or os.path.expanduser('~'), 'VIIMS-HeadLampMeter')
os.makedirs(user_data_dir, exist_ok=True)
config_full_path = os.path.join(user_data_dir, config_name)

if not os.path.exists(config_full_path) and os.path.exists(default_config_path):
    shutil.copyfile(default_config_path, config_full_path)

config = configparser.ConfigParser()
config.read(config_full_path)

# ------------------------------------------------------------------
# Kalibrasi intensitas: nilai piksel kamera -> candela
# ------------------------------------------------------------------
# Format utama: section [kalibrasi_candela] di config.ini,
# tiap baris = <candela dari kalibrator> = <nilai piksel mentah kamera>, contoh
#   [kalibrasi_candela]
#   9000 = 85.2
#   10000 = 97.4
#   12000 = 121.6
# Di antara dua titik dihitung linear (interpolasi), sehingga tiap titik
# yang dimasukkan dari kalibrator terbaca persis sama. Di luar rentang
# titik, garis dua titik ujung diperpanjang (ekstrapolasi).
# Fallback: slope/intercept (format lama). Kalibrasi lama tanpa
# intensity_unit berbasis lux dan dikonversi dengan cd = lux x jarak^2.
DEFAULT_INTENSITY_CAL = {'points': None, 'slope': 1.0, 'intercept': 0.0}
PIXEL_SATURATION_LEVEL = 250  # rata-rata piksel di atas ini = kamera jenuh, nilai tidak valid

def normalize_calibration_points(points):
    """Urutkan titik (piksel, cd) dan gabungkan piksel yang sama (cd dirata-rata)."""
    grouped = {}
    for px, cd in points:
        grouped.setdefault(round(float(px), 1), []).append(float(cd))
    return [(px, sum(cds) / len(cds)) for px, cds in sorted(grouped.items())]

CALIBRATION_POINTS_SECTION = 'kalibrasi_candela'

def format_cd(value):
    """12000.0 -> '12.000' (format angka Indonesia)."""
    return f"{value:,.0f}".replace(',', '.')

def write_calibration_points(cfg, points):
    """Simpan titik kalibrasi ke config: <candela> = <piksel mentah>."""
    if cfg.has_section(CALIBRATION_POINTS_SECTION):
        cfg.remove_section(CALIBRATION_POINTS_SECTION)
    cfg.add_section(CALIBRATION_POINTS_SECTION)
    for px, cd in points:
        cfg.set(CALIBRATION_POINTS_SECTION, f"{cd:g}", f"{px:.1f}")

def read_calibration_points(cfg):
    if not cfg.has_section(CALIBRATION_POINTS_SECTION):
        return []
    return normalize_calibration_points(
        [(float(px), float(cd)) for cd, px in cfg.items(CALIBRATION_POINTS_SECTION)])

def read_intensity_calibration(cfg):
    """Membaca kalibrasi intensitas dari config. Mengembalikan dict {'points', 'slope', 'intercept'}."""
    points = read_calibration_points(cfg)
    if len(points) >= 2:
        return {'points': points, 'slope': None, 'intercept': None}

    slope = cfg.getfloat('camera_calibration', 'intensity_slope')
    intercept = cfg.getfloat('camera_calibration', 'intensity_intercept')
    unit = cfg.get('camera_calibration', 'intensity_unit', fallback='lux').strip().lower()
    if unit != 'candela':
        factor = cfg.getfloat('headlamp_settings', 'test_distance_meters', fallback=1.0) ** 2
        slope, intercept = slope * factor, intercept * factor
    return {'points': None, 'slope': slope, 'intercept': intercept}

def pixel_to_candela(cal, pixel_value):
    """Konversi nilai piksel ke candela memakai kalibrasi dari read_intensity_calibration."""
    points = cal.get('points')
    if points and len(points) >= 2:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        if pixel_value <= xs[0]:
            i = 0
        elif pixel_value >= xs[-1]:
            i = len(xs) - 2
        else:
            i = bisect.bisect_right(xs, pixel_value) - 1
        x0, x1, y0, y1 = xs[i], xs[i + 1], ys[i], ys[i + 1]
        cd = y0 + (y1 - y0) * (pixel_value - x0) / (x1 - x0)
    else:
        cd = cal['slope'] * pixel_value + cal['intercept']
    return max(0.0, cd)

# Ukuran ROI (piksel), bisa diatur di config.ini [headlamp_settings]:
#   search_roi_width / search_roi_height : kotak pencarian sorot lampu (kotak hijau), di tengah gambar
#   avg_roi_size                         : kotak rata-rata di pusat sorot -> nilai piksel mentah
# PENTING: mengubah avg_roi_size mengubah nilai piksel mentah -> kalibrasi candela harus diulang.
DEFAULT_ROI_SETTINGS = {'search_w': 450, 'search_h': 250, 'avg_size': 50}
BEAM_CORE_RATIO = 0.95  # piksel >= 95% dari nilai terterang dianggap inti sorot

def read_roi_settings(cfg):
    return {
        'search_w': cfg.getint('headlamp_settings', 'search_roi_width', fallback=DEFAULT_ROI_SETTINGS['search_w']),
        'search_h': cfg.getint('headlamp_settings', 'search_roi_height', fallback=DEFAULT_ROI_SETTINGS['search_h']),
        'avg_size': cfg.getint('headlamp_settings', 'avg_roi_size', fallback=DEFAULT_ROI_SETTINGS['avg_size']),
    }

def measure_beam_pixel(gray_frame, roi=None):
    """Cara ukur piksel yang SAMA untuk pengujian dan kalibrasi:
    1. Di kotak pencarian tengah, cari inti sorot = area yang terangnya >= 95% dari titik terterang.
    2. Pusat sorot = titik tengah area inti itu (bukan piksel terang pertama, supaya tetap
       di tengah walau intinya rata/jenuh).
    3. Nilai piksel mentah = rata-rata kotak avg_size x avg_size di pusat sorot.
    Mengembalikan (mean_pixel atau None, beam_center, search_rect)."""
    roi = roi or DEFAULT_ROI_SETTINGS
    frame_height, frame_width = gray_frame.shape[:2]
    search_w, search_h, avg_size = roi['search_w'], roi['search_h'], roi['avg_size']
    roi_x = max(0, int(frame_width / 2 - search_w / 2))
    roi_y = max(0, int(frame_height / 2 - search_h / 2))
    roi_x2, roi_y2 = min(roi_x + search_w, frame_width), min(roi_y + search_h, frame_height)
    search_roi = gray_frame[roi_y:roi_y2, roi_x:roi_x2]
    search_rect = (roi_x, roi_y, roi_x2, roi_y2)
    if search_roi.size == 0:
        return None, None, search_rect

    # Haluskan sedikit agar noise satu-dua piksel tidak dianggap titik terterang
    blurred = cv2.GaussianBlur(search_roi, (5, 5), 0)
    _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(blurred)

    core_mask = (blurred >= max_val * BEAM_CORE_RATIO).astype(np.uint8)
    _n, labels, _stats, centroids = cv2.connectedComponentsWithStats(core_mask)
    core_label = labels[max_loc[1], max_loc[0]]  # area inti yang memuat titik terterang
    cx, cy = centroids[core_label]
    beam_x, beam_y = int(round(cx)) + roi_x, int(round(cy)) + roi_y

    ax, ay = max(0, beam_x - avg_size // 2), max(0, beam_y - avg_size // 2)
    avg_roi = gray_frame[ay:ay + avg_size, ax:ax + avg_size]
    mean_pixel = cv2.mean(avg_roi)[0] if avg_roi.size > 0 else None
    return mean_pixel, (beam_x, beam_y), search_rect

## App Setting
APP_TITLE = config['app']['APP_TITLE']
APP_SUBTITLE = config['app']['APP_SUBTITLE']
IMG_LOGO_PEMKAB = config['app']['IMG_LOGO_PEMKAB']
IMG_LOGO_DISHUB = config['app']['IMG_LOGO_DISHUB']
LB_PEMKAB = config['app']['LB_PEMKAB']
LB_DISHUB = config['app']['LB_DISHUB']
LB_UNIT = config['app']['LB_UNIT']
LB_UNIT_ADDRESS = config['app']['LB_UNIT_ADDRESS']

# SQL setting
DB_HOST = "187.77.112.162"
DB_USER = "Pndujikir2026!"
DB_PASSWORD = "@PndKir2026!"

DB_NAME = "pkbpandeglang"
TB_DATA = "tb_cekident"
TB_USER = "users"
TB_MERK = "merk"
TB_BAHAN_BAKAR = "bahanbakar"
TB_WARNA = "warna"
TB_DATA_MASTER = "identkendaraan"

FTP_HOST = "187.117.112.162"
FTP_USER = "root"
FTP_PASS = "@SorongNew2026"

class ScreenHome(MDScreen):
    def __init__(self, **kwargs):
        super(ScreenHome, self).__init__(**kwargs)
        Clock.schedule_once(self.delayed_init, 1)
    
    def delayed_init(self, dt):
        self.ids.lb_title.text = APP_TITLE
        self.ids.lb_subtitle.text = APP_SUBTITLE        
        self.ids.img_pemkab.source = f'assets/images/{IMG_LOGO_PEMKAB}'
        self.ids.img_dishub.source = f'assets/images/{IMG_LOGO_DISHUB}'
        self.ids.lb_pemkab.text = LB_PEMKAB
        self.ids.lb_dishub.text = LB_DISHUB
        self.ids.lb_unit.text = LB_UNIT
        self.ids.lb_unit_address.text = LB_UNIT_ADDRESS

    def on_enter(self):
        Clock.schedule_interval(self.regular_update_carousel, 3)

    def on_leave(self):
        Clock.unschedule(self.regular_update_carousel)

    def regular_update_carousel(self, dt):
        try:
            self.ids.carousel.index += 1

        except Exception as e:
            toast_msg = f'Gagal Memperbaharui Tampilan Carousel'
            toast_msg = f'Error Update Carousel: {e}'
            toast(toast_msg)                

    def exec_navigate_home(self):
        try:
            self.screen_manager.current = 'screen_home'

        except Exception as e:
            toast_msg = f'Error Navigate to Home Screen: {e}'
            toast(toast_msg)        

    def exec_navigate_login(self):
        global dt_user
        try:
            if (dt_user == ""):
                self.screen_manager.current = 'screen_login'
            else:
                toast(f"Anda sudah login sebagai {dt_user}")

        except Exception as e:
            toast_msg = f'Terjadi kesalahan saat berpindah ke halaman Login'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")  

    def exec_navigate_main(self):
        try:
            self.screen_manager.current = 'screen_main'

        except Exception as e:
            toast_msg = f'Terjadi kesalahan saat berpindah ke halaman Utama'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")  

class ScreenLogin(MDScreen):
    def __init__(self, **kwargs):
        super(ScreenLogin, self).__init__(**kwargs)
        Clock.schedule_once(self.delayed_init, 1)
    
    def delayed_init(self, dt):
        self.ids.lb_title.text = APP_TITLE
        self.ids.lb_subtitle.text = APP_SUBTITLE  
        self.ids.img_pemkab.source = f'assets/images/{IMG_LOGO_PEMKAB}'
        self.ids.img_dishub.source = f'assets/images/{IMG_LOGO_DISHUB}'
        self.ids.lb_pemkab.text = LB_PEMKAB
        self.ids.lb_dishub.text = LB_DISHUB
        self.ids.lb_unit.text = LB_UNIT
        self.ids.lb_unit_address.text = LB_UNIT_ADDRESS

    def exec_cancel(self):
        try:
            self.ids.tx_username.text = ""
            self.ids.tx_password.text = ""    
        except Exception as e:
            toast_msg = f'error Login: {e}'

    def exec_login(self):
        global mydb, dt_id_user, dt_user, dt_foto_user
        import bcrypt  # Pastikan library bcrypt sudah terinstall
        screen_main = self.screen_manager.get_screen('screen_main')

        mycursor = None
        try:
            input_email = self.ids.tx_username.text.strip()  # tx_username digunakan untuk input email
            input_password = self.ids.tx_password.text

            if not input_email or not input_password:
                toast("Email dan password wajib diisi")
                return

            # exec_reload_database sudah menampilkan toast sendiri kalau gagal
            if not screen_main.exec_reload_database():
                return

            mycursor = mydb.cursor()
            # Hanya user head lamp (tipe_user = '3') yang boleh login
            query = "SELECT id, name, email, password, id_sumber FROM web_users WHERE email = %s AND tipe_user = '3'"

            mycursor.execute(query, (input_email,))
            myresult = mycursor.fetchone()

            if myresult:
                db_id = myresult[0]
                db_name = myresult[1]
                db_hashed_password = myresult[3]
                db_id_sumber = myresult[4]

                # Verifikasi menggunakan Bcrypt (password NULL/kosong di DB dianggap tidak cocok)
                if db_hashed_password and bcrypt.checkpw(input_password.encode('utf-8'), db_hashed_password.encode('utf-8')):
                    toast(f"Berhasil Masuk, Selamat Datang {db_name}")

                    # Simpan data ke variabel global
                    dt_id_user = db_id_sumber
                    dt_user = db_name
                    dt_foto_user = "" # web_users biasanya tidak ada kolom image
                    
                    self.ids.tx_username.text = ""
                    self.ids.tx_password.text = "" 
                    self.screen_manager.current = 'screen_main'
                else:
                    toast("maaf username dan password tidak sesuai")
            else:
                toast("maaf username dan password tidak sesuai")

        except Exception as e:
            Logger.error(f"Login Error: {e}")
            toast("Gagal masuk, periksa koneksi database")

        finally:
            if mycursor is not None:
                try:
                    mycursor.close()
                except Exception:
                    pass

    def exec_navigate_home(self):
        try:
            self.screen_manager.current = 'screen_home'

        except Exception as e:
            toast_msg = f'Gagal Berpindah ke Halaman Awal'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")

    def exec_navigate_login(self):
        global dt_user
        try:
            if (dt_user == ""):
                self.screen_manager.current = 'screen_login'
            else:
                toast_msg = f"Anda sudah login sebagai {dt_user}"
                toast(toast_msg)
                Logger.info(f"{self.name}: {toast_msg}")  

        except Exception as e:
            toast_msg = f'Gagal Berpindah ke Halaman Login'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")  

    def exec_navigate_main(self):
        try:
            self.screen_manager.current = 'screen_main'

        except Exception as e:
            toast_msg = f'Gagal Berpindah ke Halaman Utama'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}") 

class ScreenMain(MDScreen):   
    def __init__(self, **kwargs):
        super(ScreenMain, self).__init__(**kwargs)
        global dt_user, dt_foto_user, dt_no_antri, dt_no_pol, dt_no_uji, dt_sts_uji, dt_nama
        global dt_merk, dt_type, dt_jns_kend, dt_jbb, dt_brt_ksg, dt_bhn_bkr, dt_warna, dt_chasis, dt_no_mesin
        global dt_id_user
        global hlm_right_value, hlm_right_flag
        global hlm_left_value, hlm_left_flag
        global hlm_diff_right_value, hlm_diff_right_flag
        global hlm_diff_left_value, hlm_diff_left_flag
        global dt_dash_pendaftaran, dt_dash_belum_uji, dt_dash_sudah_uji
        global hlm_flag

        dt_user = dt_foto_user = dt_no_antri = dt_no_pol = dt_no_uji = dt_sts_uji = dt_nama = ""
        dt_merk = dt_type = dt_jns_kend = dt_jbb = dt_brt_ksg = dt_bhn_bkr = dt_warna = dt_chasis = dt_no_mesin = ""
        dt_dash_pendaftaran = dt_dash_belum_uji = dt_dash_sudah_uji = 0
        
        hlm_right_value = hlm_right_flag = 2
        hlm_left_value = hlm_left_flag = 2
        hlm_diff_right_value = hlm_diff_right_flag = 2
        hlm_diff_left_value = hlm_diff_left_flag = 2
        hlm_flag = 2 

        Clock.schedule_once(self.delayed_init, 1)

    def delayed_init(self, dt):   
        self.ids.lb_title.text = APP_TITLE
        self.ids.lb_subtitle.text = APP_SUBTITLE              
        self.ids.img_pemkab.source = f'assets/images/{IMG_LOGO_PEMKAB}'
        self.ids.img_dishub.source = f'assets/images/{IMG_LOGO_DISHUB}'
        self.ids.lb_pemkab.text = LB_PEMKAB
        self.ids.lb_dishub.text = LB_DISHUB
        self.ids.lb_unit.text = LB_UNIT
        self.ids.lb_unit_address.text = LB_UNIT_ADDRESS
        
        Clock.schedule_interval(self.regular_update_display, 1)

    def on_enter(self):
        self.exec_reload_database()
        
        self.exec_reload_table()

    def regular_update_display(self, dt):
        try:
            current_time = str(time.strftime("%H:%M:%S", time.localtime()))
            current_date = str(time.strftime("%d/%m/%Y", time.localtime()))
            
            screens_to_update = ['screen_home', 'screen_login', 'screen_Head_lamp', 'screen_Calibration']
            for screen_name in screens_to_update:
                screen = self.screen_manager.get_screen(screen_name)
                screen.ids.lb_time.text = current_time
                screen.ids.lb_date.text = current_date

            self.ids.lb_time.text = current_time
            self.ids.lb_date.text = current_date
            self.ids.lb_dash_pendaftaran.text = str(dt_dash_pendaftaran)
            self.ids.lb_dash_belum_uji.text = str(dt_dash_belum_uji)
            self.ids.lb_dash_sudah_uji.text = str(dt_dash_sudah_uji)
            
            login_text = f'Login Sebagai: \n{dt_user}' if dt_user else 'Silahkan Login'
            if dt_user and dt_foto_user != "":
                user_image = f'https://{FTP_HOST}/ujikir/foto_user/{dt_foto_user}'
            else:
                user_image = 'assets/images/icon-login.png'

            for screen_name in ['screen_home', 'screen_login', 'screen_Head_lamp', 'screen_Calibration']:
                try:
                    screen = self.screen_manager.get_screen(screen_name)
                    screen.ids.lb_operator.text = login_text
                    if hasattr(screen.ids, 'img_user'):
                        screen.ids.img_user.source = user_image
                except (KeyError, AttributeError):
                    pass
            
            self.ids.lb_operator.text = login_text
            self.ids.img_user.source = user_image
            self.ids.bt_logout.disabled = not dt_user

        except Exception as e:
            toast('Gagal Memperbaharui Tampilan')
            Logger.error(f"{self.name}: Update Display Error, {e}")

    def exec_reload_database(self):
        global mydb
        # Tutup koneksi lama dulu supaya koneksi tidak menumpuk di server MySQL
        old_db = globals().get('mydb')
        if old_db is not None:
            try:
                old_db.close()
            except Exception:
                pass
        mydb = None

        try:
            mydb = mysql.connector.connect(host = DB_HOST,user = DB_USER,password = DB_PASSWORD, database = DB_NAME)
            return True
        except Exception as e:
            toast_msg = f'Gagal Menginisiasi Database'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")
            return False

    def exec_reload_table(self):
        print("\n--- FUNGSI exec_reload_table (VERSI PERBAIKAN) DIPANGGIL ---")
        global mydb, db_antrian, db_merk, db_bahan_bakar, db_warna
        global dt_dash_pendaftaran, dt_dash_belum_uji, dt_dash_sudah_uji

        try:
            cursor = mydb.cursor()
            today = str(time.strftime("%Y-%m-%d", time.localtime()))

            cursor.execute(f"SELECT ID, DESCRIPTION FROM {TB_MERK}")
            db_merk = np.array(cursor.fetchall())
            cursor.execute(f"SELECT id_warna, nama FROM {TB_WARNA}")
            db_warna = np.array(cursor.fetchall())
            
            query_pendaftaran = f"SELECT COUNT(*) FROM {TB_DATA} WHERE DATE(tgl_daftar) = %s"
            cursor.execute(query_pendaftaran, (today,))
            dt_dash_pendaftaran = cursor.fetchone()[0] or 0

            query_sudah_uji = f"SELECT COUNT(*) FROM {TB_DATA} WHERE DATE(tgl_daftar) = %s AND hlm_flag IN (0, 1)"
            cursor.execute(query_sudah_uji, (today,))
            dt_dash_sudah_uji = cursor.fetchone()[0] or 0
            
            dt_dash_belum_uji = dt_dash_pendaftaran - dt_dash_sudah_uji
            
            query_table = f"""
                SELECT noantrian, nopol, nouji, statusuji, merk, type, idjeniskendaraan, 
                    warna, th_buat, hlm_flag 
                FROM {TB_DATA} 
                WHERE hlm_flag = 2 AND DATE(tgl_daftar) = %s
            """
            cursor.execute(query_table, (today,))
            result_tb_antrian = cursor.fetchall()
            
            db_antrian = np.array(result_tb_antrian).T if result_tb_antrian else np.array([])
            cursor.close()

        except Exception as e:
            toast('Gagal mengambil data antrian harian')
            Logger.error(f"{self.name}: Reload Table Error, {e}")
            return
        
        try:
            layout_list = self.ids.layout_list
            layout_list.clear_widgets()
            if db_antrian.size == 0:
                layout_list.add_widget(MDLabel(text="Semua kendaraan sudah diuji lampu.", halign="center", theme_text_color="Secondary"))
                return

            for i in range(db_antrian.shape[1]):
                merk_id = db_antrian[4, i]
                merk_name_row = db_merk[db_merk[:, 0] == merk_id]
                merk_text = merk_name_row[0, 1] if merk_name_row.size > 0 else '-'

                warna_id = db_antrian[7, i] # Indeks ke-7 sekarang adalah 'warna'
                warna_name_row = db_warna[db_warna[:, 0] == warna_id]
                warna_text = warna_name_row[0, 1] if warna_name_row.size > 0 else '-'
                
                hlm_flag_val = int(db_antrian[9, i]) if db_antrian[9, i] is not None else 2
                lampu_stat = 'Lulus' if hlm_flag_val == 1 else 'Tidak Lulus' if hlm_flag_val == 0 else 'Belum Uji'
                
                layout_list.add_widget(
                    MDCard(
                        MDLabel(text=f"{db_antrian[0, i]}", halign="center", size_hint_x=0.06),
                        MDLabel(text=f"{db_antrian[1, i]}", halign="center", size_hint_x=0.08), 
                        MDLabel(text=f"{db_antrian[2, i]}", halign="center", size_hint_x=0.09), 
                        MDLabel(text='Berkala' if db_antrian[3, i] == 'B' else 'Uji Ulang', halign="center", size_hint_x=0.07), 
                        MDLabel(text=merk_text, halign="center", size_hint_x=0.10),             
                        MDLabel(text=f"{db_antrian[5, i]}", halign="center", size_hint_x=0.12), 
                        MDLabel(text=f"{db_antrian[6, i]}", halign="center", size_hint_x=0.15), 
                        MDLabel(text=warna_text, halign="center", size_hint_x=0.08),            
                        MDLabel(text=f"{db_antrian[8, i]}", halign="center", size_hint_x=0.07), 
                        MDLabel(text=lampu_stat, halign="center", size_hint_x=0.08),           
                        ripple_behavior=True,
                        on_press=self.on_antrian_row_press,
                        padding="10dp", id=f"card_antrian{i}",
                        size_hint_y=None, height=dp(40)
                    )
                )
        except Exception as e:
            toast('Gagal memuat ulang tabel antrian')
            Logger.error(f"{self.name}: Gagal render tabel, {e}")
        
        self.exec_reload_database()

    def on_antrian_row_press(self, instance):
        global dt_user, dt_no_antri, dt_no_pol, dt_no_uji, dt_sts_uji, dt_merk, dt_type
        global dt_jns_kend, dt_jbb, dt_brt_ksg, dt_bhn_bkr, dt_warna, dt_nama, dt_thn_buat, hlm_flag

        try:
            if not dt_user:
                toast("Silakan login terlebih dahulu.")
                return

            row = int(str(instance.id).replace("card_antrian", ""))
            dt_no_antri = db_antrian[0, row]
            dt_no_pol = db_antrian[1, row]
            dt_no_uji = db_antrian[2, row]
            dt_sts_uji = db_antrian[3, row]
            dt_merk = db_antrian[4, row]
            dt_type = db_antrian[5, row]
            dt_jns_kend = db_antrian[6, row]
            dt_warna = db_antrian[7, row]
            dt_thn_buat = db_antrian[8, row]
            hlm_flag = int(db_antrian[9, row])
            
            self.screen_manager.current = 'screen_Head_lamp'

        except Exception as e:
            toast('Gagal memproses data antrian')
            Logger.error(f"{self.name}: Row Press Error, {e}")

    def exec_logout(self):
        global dt_user
        dt_user = ""
        self.screen_manager.current = 'screen_login'

    def exec_navigate_home(self):
        try:
            self.screen_manager.current = 'screen_home'
        except Exception as e:
            toast_msg = f'Terjadi kesalahan saat berpindah ke halaman Beranda'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")   

    def exec_navigate_login(self):
        global dt_user
        try:
            if (dt_user == ""):
                self.screen_manager.current = 'screen_login'
            else:
                toast_msg = f"Anda sudah login sebagai {dt_user}"
                toast(toast_msg)
                Logger.info(f"{self.name}: {toast_msg}")
        except Exception as e:
            toast_msg = f'Terjadi kesalahan saat berpindah ke halaman Login'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")      

    def exec_navigate_main(self):
        try:
            self.screen_manager.current = 'screen_main'

        except Exception as e:
            toast_msg = f'Terjadi kesalahan saat berpindah ke halaman Utama'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")    

class ScreenHeadlamp(MDScreen):
    def __init__(self, **kwargs):
        super(ScreenHeadlamp, self).__init__(**kwargs)
        self.capture = None
        self.camera_event = None
        self.camera_is_on = False
        self.test_beam = 'jauh'
        self.test_side = 'kiri'

        # PERBAIKAN: Struktur data baru untuk menyimpan hasil lebih detail
        self.test_results = {}
        self._reset_test_results()

        self.current_cd = 0
        self.current_dev_h = 0
        self.current_dev_v = 0
        self.countdown_seconds = config.getint('headlamp_settings', 'count_starting_lamp', fallback=5)
        self.countdown_event = None

        try:
            config.read(config_full_path)
            self.TEST_DISTANCE_METERS = config.getfloat('headlamp_settings', 'test_distance_meters')
            self.CAM_WIDTH = config.getint('headlamp_settings', 'camera_width')
            self.CAM_HEIGHT = config.getint('headlamp_settings', 'camera_height')
            self.REF_POINT_X = config.getint('headlamp_settings', 'ref_point_x')
            self.REF_POINT_Y = config.getint('headlamp_settings', 'ref_point_y')
            self.PIXELS_PER_DEGREE_HORIZONTAL = config.getfloat('headlamp_settings', 'pixels_per_degree_horizontal')
            self.MM_PER_PIXEL_VERTICAL = config.getfloat('headlamp_settings', 'mm_per_pixel_vertical')
            self.MIN_CANDELA_THRESHOLD = config.getfloat('headlamp_settings', 'min_candela_lulus')
            self.MAX_DEVIATION_RIGHT_DEG = config.getfloat('headlamp_settings', 'max_deviation_right_deg')
            self.MAX_DEVIATION_LEFT_DEG = config.getfloat('headlamp_settings', 'max_deviation_left_deg')
            self.MAX_VERTICAL_DEVIATION_PERCENT = config.getfloat('headlamp_settings', 'max_vertical_deviation_percent')
            self.ROI_SETTINGS = read_roi_settings(config)
            self.CAMERA_INDEX = config.getint('headlamp_settings', 'camera_index', fallback=0)
            Logger.info(f"{self.name}: Pengaturan Headlamp berhasil dimuat.")
        except Exception as e:
            toast("Gagal memuat config.ini, menggunakan nilai default.")
            Logger.error(f"{self.name}: Error saat membaca config.ini: {e}")
            # Fallback values
            self.TEST_DISTANCE_METERS, self.CAM_WIDTH, self.CAM_HEIGHT = 1.0, 640, 480
            self.REF_POINT_X, self.REF_POINT_Y = 320, 240
            self.PIXELS_PER_DEGREE_HORIZONTAL, self.MM_PER_PIXEL_VERTICAL = 50.0, 1.5
            self.MIN_CANDELA_THRESHOLD = 12000.0
            self.MAX_DEVIATION_RIGHT_DEG, self.MAX_DEVIATION_LEFT_DEG = 0.57, 1.15
            self.MAX_VERTICAL_DEVIATION_PERCENT = 1.3
            self.ROI_SETTINGS = dict(DEFAULT_ROI_SETTINGS)
            self.CAMERA_INDEX = 0

        self.current_saturated = False
        Clock.schedule_once(self.delayed_init, 1)

    def delayed_init(self, dt):
        self.ids.lb_title.text = APP_TITLE
        self.ids.lb_subtitle.text = APP_SUBTITLE
        self.ids.img_pemkab.source = f'assets/images/{IMG_LOGO_PEMKAB}'
        self.ids.img_dishub.source = f'assets/images/{IMG_LOGO_DISHUB}'
        self.ids.lb_pemkab.text = LB_PEMKAB
        self.ids.lb_dishub.text = LB_DISHUB
        self.ids.lb_unit.text = LB_UNIT
        self.ids.lb_unit_address.text = LB_UNIT_ADDRESS

    # PERBAIKAN: Struktur data baru
    def _reset_test_results(self):
        """Mereset struktur data untuk menyimpan hasil yang lebih detail."""
        default_result = {'cd': 0, 'dev_h': 0, 'dev_v': 0,
                          'intensity_flag': 2, 'deviation_flag': 2, 'status': 2}
        self.test_results = {
            'jauh_kiri': default_result.copy(),
            'jauh_kanan': default_result.copy(),
            'dekat_kiri': default_result.copy(),
            'dekat_kanan': default_result.copy()
        }


    def on_leave(self, *args):
        if self.camera_is_on: self.stop_camera()
        if self.countdown_event: self.countdown_event.cancel(); self.countdown_event = None


    def on_enter(self, *args):
        """Dipanggil saat layar ditampilkan."""
        try:
            config.read(config_full_path)
            self.INTENSITY_CAL = read_intensity_calibration(config)
            self.CAMERA_EXPOSURE = config.getfloat('camera_calibration', 'exposure', fallback=-4)
        except Exception as e:
            Logger.error(f"{self.name}: Kalibrasi intensitas tidak valid, memakai default - {e}")
            self.INTENSITY_CAL, self.CAMERA_EXPOSURE = dict(DEFAULT_INTENSITY_CAL), -4
        try:
            self.ids.lb_no_antrian.text = str(dt_no_antri)
            self.ids.lb_no_pol.text = str(dt_no_pol)
            self.ids.lb_no_uji.text = str(dt_no_uji)
        except Exception as e:
            Logger.error(f"{self.name}: Gagal mengisi label identitas - {e}")
        
        self._reset_test_results()
        self.ids.camera_view.texture = None
        self.ids.lb_countdown.text = ""
        self.ids.lb_test_result.text = "-"
        
        # Atur status DAN warna default saat layar dibuka
        self.select_beam('jauh')
        self.select_side('kiri')

    def select_beam(self, beam_type):
        """Mengatur jenis lampu dan mengubah warna background, teks, dan ikon."""
        self.test_beam = beam_type
        
        selected_color = self.theme_cls.colors["Blue"]["200"] 
        unselected_color = (0.9, 0.9, 0.9, 1)
        
        # Atur warna background
        self.ids.btn_jauh.md_bg_color = selected_color if beam_type == 'jauh' else unselected_color
        self.ids.btn_dekat.md_bg_color = selected_color if beam_type == 'dekat' else unselected_color
        
        # PERBAIKAN: Atur warna teks DAN ikon agar kontras
        self.ids.btn_jauh.text_color = "white" if beam_type == 'jauh' else "black"
        self.ids.btn_jauh.icon_color = "white" if beam_type == 'jauh' else "black"
        
        self.ids.btn_dekat.text_color = "white" if beam_type == 'dekat' else "black"
        self.ids.btn_dekat.icon_color = "white" if beam_type == 'dekat' else "black"
            
        self._update_info_panel()

    def select_side(self, side_type):
        """Mengatur sisi lampu dan mengubah warna background, teks, dan ikon."""
        self.test_side = side_type
        
        selected_color = self.theme_cls.colors["Blue"]["200"]
        unselected_color = (0.9, 0.9, 0.9, 1)
        
        # Atur warna background
        self.ids.btn_kiri.md_bg_color = selected_color if side_type == 'kiri' else unselected_color
        self.ids.btn_kanan.md_bg_color = selected_color if side_type == 'kanan' else unselected_color
        
        # PERBAIKAN: Atur warna teks DAN ikon agar kontras
        self.ids.btn_kiri.text_color = "white" if side_type == 'kiri' else "black"
        self.ids.btn_kiri.icon_color = "white" if side_type == 'kiri' else "black"

        self.ids.btn_kanan.text_color = "white" if side_type == 'kanan' else "black"
        self.ids.btn_kanan.icon_color = "white" if side_type == 'kanan' else "black"
            
        self._update_info_panel()

    def _update_info_panel(self):
            """Memperbarui semua label informasi di panel kanan, termasuk status kelulusan."""
            key = f"{self.test_beam}_{self.test_side}"
            result = self.test_results.get(key, {})
            
            # Update info bagian dan nilai terukur (tetap sama)
            bagian_uji = f"Lampu {self.test_beam.capitalize()} {self.test_side.capitalize()}"
            self.ids.lb_info_bagian.text = bagian_uji
            self.ids.lb_info_daya.text = f"{result.get('cd', 0):.0f} Cdl"
            dev_h, dev_v = result.get('dev_h', 0), result.get('dev_v', 0)
            dev_h_text = f"{abs(dev_h):.2f}° {'Kiri' if dev_h < 0 else 'Kanan'}"
            dev_v_text = f"{abs(dev_v):.2f}% {'Bawah' if dev_v < 0 else 'Atas'}"
            self.ids.lb_info_penyimpangan.text = f"H: {dev_h_text} | V: {dev_v_text}"

            # PERBAIKAN: Logika baru untuk mengisi label status
            # Status Daya Pancar
            intensity_flag = result.get('intensity_flag', 2) # 2 = Belum diuji
            if intensity_flag == 1:
                self.ids.lb_info_daya_status.text = "(LULUS)"
                self.ids.lb_info_daya_status.text_color = (0.2, 0.8, 0.2, 1) # Hijau
            elif intensity_flag == 0:
                self.ids.lb_info_daya_status.text = "(TIDAK LULUS)"
                self.ids.lb_info_daya_status.text_color = (1, 0.2, 0.2, 1) # Merah
            else:
                self.ids.lb_info_daya_status.text = "(-)"
                self.ids.lb_info_daya_status.text_color = "white"

            # Status Penyimpangan
            deviation_flag = result.get('deviation_flag', 2) # 2 = Belum diuji
            if deviation_flag == 1:
                self.ids.lb_info_penyimpangan_status.text = "(LULUS)"
                self.ids.lb_info_penyimpangan_status.text_color = (0.2, 0.8, 0.2, 1) # Hijau
            elif deviation_flag == 0:
                self.ids.lb_info_penyimpangan_status.text = "(TIDAK LULUS)"
                self.ids.lb_info_penyimpangan_status.text_color = (1, 0.2, 0.2, 1) # Merah
            else:
                self.ids.lb_info_penyimpangan_status.text = "(-)"
                self.ids.lb_info_penyimpangan_status.text_color = "white"

    def exec_open_camera(self):
        if self.camera_is_on: self.stop_camera()
        else: self.start_camera()

    def exec_start_test(self):
        if not self.camera_is_on: toast("Kamera belum dibuka. Tekan 'BUKA' terlebih dahulu."); return
        if self.countdown_event: toast("Pengujian sedang berjalan."); return
        self.countdown_value = self.countdown_seconds
        self.ids.lb_countdown.text = str(self.countdown_value)
        self.countdown_event = Clock.schedule_interval(self._update_countdown, 1)

    def _update_countdown(self, dt):
        self.countdown_value -= 1
        self.ids.lb_countdown.text = str(self.countdown_value) if self.countdown_value > 0 else "Selesai!"
        if self.countdown_value <= 0: self._finish_test()

    def _finish_test(self):
        if self.countdown_event: self.countdown_event.cancel(); self.countdown_event = None
        key = f"{self.test_beam}_{self.test_side}"

        # Kamera jenuh -> hanya peringatan; hasil tetap dicatat
        if self.current_saturated:
            toast("Peringatan: kamera jenuh, nilai daya bisa tidak akurat. Pertimbangkan turunkan exposure.", duration=5)
            Logger.warning(f"{self.name}: Hasil {key} dicatat saat kamera jenuh.")

        # PERBAIKAN: Panggil fungsi baru untuk mendapatkan semua status
        intensity_flag, deviation_flag, overall_status = self._calculate_pass_fail(
            self.current_cd, self.current_dev_h, self.current_dev_v, self.test_side)

        # Simpan semua data ke dictionary
        self.test_results[key]['cd'] = self.current_cd
        self.test_results[key]['dev_h'] = self.current_dev_h
        self.test_results[key]['dev_v'] = self.current_dev_v
        self.test_results[key]['intensity_flag'] = intensity_flag
        self.test_results[key]['deviation_flag'] = deviation_flag
        self.test_results[key]['status'] = overall_status

        # Update UI
        self.ids.lb_test_result.text = "LULUS" if overall_status else "TIDAK LULUS"
        self.ids.lb_test_result.md_bg_color = (0,0.7,0,1) if overall_status else (0.9,0,0,1)
        self._update_info_panel()
        Clock.schedule_once(lambda dt: setattr(self.ids.lb_countdown, 'text', ''), 1)

    def start_camera(self):
        self.capture = cv2.VideoCapture(self.CAMERA_INDEX, cv2.CAP_DSHOW)
        if not self.capture.isOpened(): toast("Error: Tidak dapat membuka kamera."); self.capture = None; return
        self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.CAM_WIDTH)
        self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.CAM_HEIGHT)
        # Pengaturan kamera disamakan dengan halaman Kalibrasi agar nilai piksel sebanding
        self.capture.set(cv2.CAP_PROP_AUTOFOCUS, 0)
        self.capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0)
        self.capture.set(cv2.CAP_PROP_AUTO_WB, 0)
        self.capture.set(cv2.CAP_PROP_EXPOSURE, self.CAMERA_EXPOSURE)
        self.camera_event = Clock.schedule_interval(self.update_camera_feed, 1.0 / 30.0)
        self.camera_is_on = True

    def stop_camera(self):
        if self.camera_event: self.camera_event.cancel(); self.camera_event = None
        if self.capture: self.capture.release(); self.capture = None
        self.camera_is_on = False
        self.ids.camera_view.texture = None

    def update_camera_feed(self, dt):
        if not self.capture: return
        ret, frame = self.capture.read()
        if not ret: return
        processed_frame = self.analyze_frame(frame)
        buf = cv2.flip(processed_frame, 0).tobytes()
        texture = Texture.create(size=(frame.shape[1], frame.shape[0]), colorfmt='bgr')
        texture.blit_buffer(buf, colorfmt='bgr', bufferfmt='ubyte')
        self.ids.camera_view.texture = texture

    def convert_pixel_to_candela(self, pixel_value):
        return pixel_to_candela(self.INTENSITY_CAL, pixel_value)

    # def analyze_frame(self, frame):
    #     gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    #     display_frame = frame
    #     (_minVal, _maxVal, _minLoc, maxLoc) = cv2.minMaxLoc(gray_frame)
    #     beam_center_x, beam_center_y = maxLoc
    #     roi_size = 50
    #     roi_x, roi_y = max(0, beam_center_x - roi_size // 2), max(0, beam_center_y - roi_size // 2)
    #     roi_gray = gray_frame[roi_y : roi_y + roi_size, roi_x : roi_x + roi_size]
    #     if roi_gray.size > 0:
    #         mean_pixel_val = cv2.mean(roi_gray)[0]
    #         self.current_cd = self.convert_pixel_to_candela(mean_pixel_val)
    #         self.current_dev_h = (beam_center_x - self.REF_POINT_X) / self.PIXELS_PER_DEGREE_HORIZONTAL
    #         pixel_dev_y = self.REF_POINT_Y - beam_center_y
    #         dev_in_mm = pixel_dev_y * self.MM_PER_PIXEL_VERTICAL
    #         self.current_dev_v = (dev_in_mm / (self.TEST_DISTANCE_METERS * 1000)) * 100
    #     cv2.circle(display_frame, (self.REF_POINT_X, self.REF_POINT_Y), 10, (255, 0, 0), 2)
    #     cv2.circle(display_frame, maxLoc, 15, (0, 255, 0), 2)
    #     cv2.putText(display_frame, f"Daya: {self.current_cd:.0f} cd", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,255), 2)
    #     return display_frame

    def analyze_frame(self, frame):
        gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        display_frame = frame

        # Cara ukur piksel sama persis dengan halaman Kalibrasi (measure_beam_pixel)
        mean_pixel_val, maxLoc, search_rect = measure_beam_pixel(gray_frame, self.ROI_SETTINGS)
        if maxLoc is None:
            # Jika ROI gagal dibuat, kembalikan frame asli
            return frame
        beam_center_x, beam_center_y = maxLoc
        roi_x, roi_y, roi_x2, roi_y2 = search_rect

        self.current_saturated = mean_pixel_val is not None and mean_pixel_val >= PIXEL_SATURATION_LEVEL

        if mean_pixel_val is not None:
            self.current_cd = self.convert_pixel_to_candela(mean_pixel_val)

            # Hitung deviasi berdasarkan 'beam_center_x/y' yang sudah terbatas
            self.current_dev_h = (beam_center_x - self.REF_POINT_X) / self.PIXELS_PER_DEGREE_HORIZONTAL
            pixel_dev_y = self.REF_POINT_Y - beam_center_y
            dev_in_mm = pixel_dev_y * self.MM_PER_PIXEL_VERTICAL
            self.current_dev_v = (dev_in_mm / (self.TEST_DISTANCE_METERS * 1000)) * 100
            
        # Gambar titik referensi (biru)
        cv2.circle(display_frame, (self.REF_POINT_X, self.REF_POINT_Y), 10, (255, 0, 0), 2)
        
        # Gambar titik terterang (hijau)
        cv2.circle(display_frame, maxLoc, 15, (0, 255, 0), 2)

        # --- TAMBAHAN VISUALISASI ---
        # 5. Gambar kotak ROI pencarian (kotak hijau persegi panjang)
        cv2.rectangle(display_frame, (roi_x, roi_y), (roi_x2, roi_y2), (0, 255, 0), 2)
        # --- AKHIR TAMBAHAN ---
        
        cv2.putText(display_frame, f"Daya: {self.current_cd:.0f} cd", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,255), 2)
        if self.current_saturated:
            cv2.putText(display_frame, "KAMERA JENUH - turunkan exposure", (10, 60),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        return display_frame

    # PERBAIKAN: Fungsi ini sekarang hanya menghitung dan mengembalikan flag
    def _calculate_pass_fail(self, cd, dev_h, dev_v, side):
        """Menghitung dan mengembalikan flag kelulusan terpisah untuk daya dan deviasi."""
        intensity_pass = cd >= self.MIN_CANDELA_THRESHOLD
        
        horizontal_pass = False
        if side == 'kiri' and abs(dev_h) <= self.MAX_DEVIATION_LEFT_DEG:
            horizontal_pass = True
        elif side == 'kanan' and abs(dev_h) <= self.MAX_DEVIATION_RIGHT_DEG:
            horizontal_pass = True
            
        # Penyimpangan vertikal (dev_v) hanya informasi, TIDAK ikut penilaian:
        # aturan pengujian hanya menilai penyimpangan kiri/kanan.
        deviation_pass = horizontal_pass
        overall_status = intensity_pass and deviation_pass

        return (1 if intensity_pass else 0, 
                1 if deviation_pass else 0, 
                1 if overall_status else 0)

    def exec_save(self):
        """Menyimpan hasil uji lampu (Flag dan Nilai Angka) ke database."""
        if not dt_no_uji:
            toast("Tidak ada data kendaraan yang dipilih.")
            return

        # Ambil data hasil uji dari dictionary internal
        jk = self.test_results['jauh_kanan']
        jl = self.test_results['jauh_kiri']

        # 1. Tentukan Kesimpulan Akhir (hlm_flag)
        all_flags = [
            jk['intensity_flag'], jk['deviation_flag'],
            jl['intensity_flag'], jl['deviation_flag']
        ]
        
        if 2 in all_flags: # Jika ada yang belum diuji
            final_hlm_flag = 2
        elif all(flag == 1 for flag in all_flags): # Jika semua lulus
            final_hlm_flag = 1
        else: # Jika ada yang gagal
            final_hlm_flag = 0
        
        # 2. Siapkan Waktu & User
        now = datetime.datetime.now()
        hlm_post = now.strftime("%Y-%m-%d %H:%M:%S") # Format lengkap agar tidak error
        hlm_user = dt_id_user

        try:
            screen_main = self.manager.get_screen('screen_main')
            screen_main.exec_reload_database()
            cursor = mydb.cursor()

            query = f"""
                UPDATE {TB_DATA} SET
                    hlm_flag = %s,
                    hlm_left_value = %s,
                    hlm_right_value = %s,
                    hlm_diff_left_value = %s,
                    hlm_diff_right_value = %s,
                    hlm_user = %s,
                    hlm_post = %s,
                    hlm_right_flag = %s,
                    hlm_left_flag = %s,
                    hlm_diff_right_flag = %s,
                    hlm_diff_left_flag = %s
                WHERE nouji = %s
            """
            
            values = (
                final_hlm_flag,         # hlm_flag
                jl['cd'],               # hlm_left_value (Daya Kiri)
                jk['cd'],               # hlm_right_value (Daya Kanan)
                jl['dev_h'],            # hlm_diff_left_value (Penyimpangan Kiri)
                jk['dev_h'],            # hlm_diff_right_value (Penyimpangan Kanan)
                hlm_user,               # hlm_user
                hlm_post,               # hlm_post
                jk['intensity_flag'],   # hlm_right_flag
                jl['intensity_flag'],   # hlm_left_flag
                jk['deviation_flag'],   # hlm_diff_right_flag
                jl['deviation_flag'],   # hlm_diff_left_flag
                dt_no_uji               # WHERE nouji
            )
            
            cursor.execute(query, values)
            mydb.commit()

            toast(f"Data Berhasil Disimpan!")
            self.exec_print(final_hlm_flag, hlm_post)
            self.manager.current = 'screen_main'

        except Exception as e:
            toast("Gagal menyimpan data ke database.")
            Logger.error(f"{self.name}: Error saat simpan: {e}")

    def exec_print(self, final_hlm_flag, print_datetime):
        """Cetak hasil uji Head Lamp Tester ke PDF."""
        global dt_no_antri, dt_no_pol, dt_no_uji, dt_sts_uji, dt_merk, dt_type
        global dt_jns_kend, dt_warna, dt_thn_buat, dt_user, db_merk, db_warna

        try:
            try:
                merk_row = db_merk[db_merk[:, 0] == dt_merk]
                merk_text = merk_row[0, 1] if merk_row.size > 0 else str(dt_merk)
            except Exception:
                merk_text = str(dt_merk)

            try:
                warna_row = db_warna[db_warna[:, 0] == dt_warna]
                warna_text = warna_row[0, 1] if warna_row.size > 0 else str(dt_warna)
            except Exception:
                warna_text = str(dt_warna)

            sts_uji_map = {'B': 'Berkala', 'U': 'Uji Ulang', 'BR': 'Baru', 'NB': 'Numpang Uji'}
            sts_uji_text = sts_uji_map.get(dt_sts_uji, 'Mutasi')
            hasil_text = "LULUS" if final_hlm_flag == 1 else "TIDAK LULUS"

            status_map = {1: 'Lulus', 0: 'Tidak Lulus', 2: 'Belum Uji'}
            baris_uji = [
                ('Lampu Jauh Kiri', self.test_results['jauh_kiri']),
                ('Lampu Jauh Kanan', self.test_results['jauh_kanan']),
                ('Lampu Dekat Kiri', self.test_results['dekat_kiri']),
                ('Lampu Dekat Kanan', self.test_results['dekat_kanan']),
            ]

            pdf = FPDF()
            pdf.add_page()
            pdf.set_xy(0, 2)
            pdf.image(f"assets/images/{IMG_LOGO_DISHUB}", w=30.0, h=0, x=20)
            pdf.set_xy(0, 2)
            pdf.image(f"assets/images/{IMG_LOGO_PEMKAB}", w=30.0, h=0, x=180)
            pdf.set_font('Arial', 'B', 18.0)
            pdf.cell(ln=1, h=5.0, w=0)
            pdf.cell(ln=1, h=10.0, align='C', w=0, txt=LB_DISHUB, border=0)
            pdf.set_font('Arial', 'B', 13.0)
            pdf.cell(ln=1, h=8.0, align='C', w=0, txt=LB_UNIT, border=0)
            pdf.cell(ln=1, h=5.0, w=0)

            # Blok Info Kendaraan
            pdf.set_font('Arial', 'B', 14.0)
            pdf.cell(ln=0, h=10.0, align='L', w=0, txt=f"Tanggal: {print_datetime}", border=0)
            pdf.cell(ln=1, h=10.0, align='R', w=0, txt=f"No Reg Kend: {dt_no_pol}", border=0)
            pdf.cell(ln=0, h=10.0, align='L', w=0, txt=f"No Antrian: {dt_no_antri}", border=0)
            pdf.cell(ln=1, h=10.0, align='R', w=0, txt=f"No Uji: {dt_no_uji}", border=0)
            pdf.cell(ln=1, h=10.0, align='L', w=0, txt=f"Jenis Pengujian: {sts_uji_text}", border=0)
            pdf.cell(ln=1, h=10.0, align='L', w=0, txt=f"Jenis Kendaraan: {dt_jns_kend}", border=0)
            pdf.cell(ln=0, h=10.0, align='L', w=0, txt=f"Merk/Type: {merk_text} / {dt_type}", border=0)
            pdf.cell(ln=1, h=10.0, align='R', w=0, txt=f"Warna: {warna_text}", border=0)
            pdf.cell(ln=1, h=10.0, align='L', w=0, txt=f"Thn Buat: {dt_thn_buat}", border=0)
            pdf.cell(ln=1, h=5.0, w=0)

            # Section Tabel: HASIL UJI HEAD LAMP TESTER
            pdf.set_font('Arial', 'B', 14.0)
            pdf.cell(ln=1, h=8.0, align='L', w=0, txt="HASIL UJI HEAD LAMP TESTER", border=0)

            col_bagian, col_daya, col_devh, col_devv, col_status = 42, 32, 38, 38, 40
            pdf.set_font('Arial', 'B', 11.0)
            pdf.cell(ln=0, h=7.0, align='C', w=col_bagian, txt="Bagian", border=1)
            pdf.cell(ln=0, h=7.0, align='C', w=col_daya, txt="Daya (Cd)", border=1)
            pdf.cell(ln=0, h=7.0, align='C', w=col_devh, txt="Peny. Horizontal", border=1)
            pdf.cell(ln=0, h=7.0, align='C', w=col_devv, txt="Peny. Vertikal", border=1)
            pdf.cell(ln=1, h=7.0, align='C', w=col_status, txt="Status", border=1)

            pdf.set_font('Arial', '', 11.0)
            for label, result in baris_uji:
                dev_h, dev_v = result.get('dev_h', 0), result.get('dev_v', 0)
                dev_h_text = f"{abs(dev_h):.2f} {'Kiri' if dev_h < 0 else 'Kanan'}"
                dev_v_text = f"{abs(dev_v):.2f}% {'Bawah' if dev_v < 0 else 'Atas'}"
                pdf.cell(ln=0, h=7.0, align='L', w=col_bagian, txt=f" {label}", border=1)
                pdf.cell(ln=0, h=7.0, align='C', w=col_daya, txt=f"{result.get('cd', 0):.0f}", border=1)
                pdf.cell(ln=0, h=7.0, align='C', w=col_devh, txt=dev_h_text, border=1)
                pdf.cell(ln=0, h=7.0, align='C', w=col_devv, txt=dev_v_text, border=1)
                pdf.cell(ln=1, h=7.0, align='C', w=col_status, txt=status_map.get(result.get('status', 2), '-'), border=1)
            pdf.cell(ln=1, h=3.0, w=0)

            pdf.set_font('Arial', '', 11.0)
            pdf.cell(ln=1, h=6.0, align='L', w=0,
                     txt=f"Ambang Batas : Daya Min {self.MIN_CANDELA_THRESHOLD:.0f} Cd | "
                         f"Deviasi H Kiri Maks {self.MAX_DEVIATION_LEFT_DEG}° / Kanan Maks {self.MAX_DEVIATION_RIGHT_DEG}°", border=0)
            pdf.set_font('Arial', '', 12.0)
            pdf.cell(ln=1, h=8.0, align='L', w=0, txt=f"Petugas : {dt_user}", border=0)
            pdf.set_font('Arial', 'B', 12.0)
            pdf.cell(ln=1, h=8.0, align='L', w=0, txt=f"Status Pengujian : {hasil_text}", border=0)
            pdf.cell(ln=1, h=6.0, w=0)

            # Resume Akhir
            pdf.set_font('Arial', '', 14.0)
            pdf.cell(ln=1, h=10.0, align='C', w=0, txt="Resume Hasil Pengujian", border=0)
            pdf.set_font('Arial', 'B', 24.0)
            pdf.cell(ln=1, h=15.0, align='C', w=0, txt=hasil_text, border=0)

            documents_dir = os.path.join(os.environ["USERPROFILE"], "Documents")

            folder_name = f"Hasil_Uji_VIIMS_Head_Lamp_{time.strftime('%Y-%m-%d', time.localtime())}"
            date_folder_path = os.path.join(documents_dir, folder_name)

            if not os.path.exists(date_folder_path):
                os.makedirs(date_folder_path)

            pdf_filename = f"Hasil_Uji_No_{dt_no_antri}.pdf"
            pdf_path = os.path.join(date_folder_path, pdf_filename)

            pdf.output(pdf_path)
            toast(f"PDF tersimpan: {pdf_path}")
            os.startfile(pdf_path)
            Logger.info(f"{self.name}: PRINT_PDF_HEADLAMP antrian={dt_no_antri} nopol={dt_no_pol} path={pdf_path}")

        except Exception as e:
            toast_msg = 'Gagal mencetak PDF'
            toast(toast_msg)
            Logger.error(f"{self.name}: {toast_msg}, {e}")

    def exec_navigate_main(self):
        self.manager.current = 'screen_main'

class ScreenCalibration(MDScreen):
    def __init__(self, **kwargs):
        super(ScreenCalibration, self).__init__(**kwargs)
        self.capture = None
        self.camera_event = None
        self.camera_is_on = False
        self.calibration_data = []
        self.current_max_val = None
        # Riwayat piksel beberapa frame terakhir (~0,5 detik) supaya nilai yang dicatat stabil
        self.pixel_history = deque(maxlen=15)

        # Nilai kalibrasi default
        self.INTENSITY_CAL = dict(DEFAULT_INTENSITY_CAL)
        self.ROI_SETTINGS = dict(DEFAULT_ROI_SETTINGS)

        Clock.schedule_once(self.delayed_init, 1)

    def delayed_init(self, dt):
        """Inisialisasi label dan gambar header/footer."""
        self.ids.lb_title.text = APP_TITLE
        self.ids.lb_subtitle.text = APP_SUBTITLE
        self.ids.img_pemkab.source = f'assets/images/{IMG_LOGO_PEMKAB}'
        self.ids.img_dishub.source = f'assets/images/{IMG_LOGO_DISHUB}'
        self.ids.lb_pemkab.text = LB_PEMKAB
        self.ids.lb_dishub.text = LB_DISHUB
        self.ids.lb_unit.text = LB_UNIT
        self.ids.lb_unit_address.text = LB_UNIT_ADDRESS

    def on_enter(self):
        """Aksi saat layar dibuka: muat konfigurasi dan nyalakan kamera."""
        self.load_calibration_values()
        self.clear_data()
        self.start_camera()
        if not self.capture:
            toast("Kamera tidak ditemukan. Kembali ke menu utama.")
            Clock.schedule_once(lambda dt: self.exec_navigate_main(), 2)

    def on_leave(self):
        """Aksi saat layar ditutup: matikan kamera."""
        self.stop_camera()

    def start_camera(self):
        """Membuka device kamera dan memulai feed."""
        if self.camera_is_on:
            return
            
        local_config = configparser.ConfigParser()
        local_config.read(config_full_path)
        cam_idx = local_config.getint('headlamp_settings', 'camera_index', fallback=0)
        
        self.capture = cv2.VideoCapture(cam_idx, cv2.CAP_DSHOW)

        if not self.capture.isOpened():
            toast("Error: Tidak dapat membuka kamera.")
            self.capture = None
            return
            
        # Atur properti kamera (resolusi sama dengan halaman pengujian)
        self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, local_config.getint('headlamp_settings', 'camera_width', fallback=640))
        self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, local_config.getint('headlamp_settings', 'camera_height', fallback=480))
        self.capture.set(cv2.CAP_PROP_AUTOFOCUS, 0)
        self.capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0) 
        self.capture.set(cv2.CAP_PROP_AUTO_WB, 0) 

        # Atur exposure awal dari slider
        initial_exposure = self.ids.exposure_slider.value
        self.capture.set(cv2.CAP_PROP_EXPOSURE, initial_exposure)
        self.ids.exposure_label.text = f"Exposure: {int(initial_exposure)}"
        
        self.camera_event = Clock.schedule_interval(self.update_camera_feed, 1.0 / 30.0)
        self.camera_is_on = True

    def stop_camera(self):
        """Menghentikan feed kamera dan melepaskan device."""
        if self.camera_event:
            self.camera_event.cancel()
            self.camera_event = None
        if self.capture:
            self.capture.release()
            self.capture = None
        self.camera_is_on = False

    def on_exposure_change(self, value):
        """Dipanggil saat slider exposure diubah."""
        self.ids.exposure_label.text = f"Exposure: {int(value)}"
        if self.capture and self.camera_is_on:
            self.capture.set(cv2.CAP_PROP_EXPOSURE, value)
        # Nilai mentah ikut berubah saat exposure berubah -> data yang sudah dicatat tidak berlaku lagi
        self.pixel_history.clear()
        if self.calibration_data:
            self.calibration_data = []
            self.ids.data_log.text = ""
            toast("Exposure berubah: data kalibrasi yang belum disimpan dibersihkan, silakan input ulang.")

    def save_exposure(self):
        """Menyimpan nilai exposure slider ke config.ini [camera_calibration] exposure."""
        try:
            exposure = int(self.ids.exposure_slider.value)
            local_config = configparser.ConfigParser()
            local_config.read(config_full_path)
            if not local_config.has_section('camera_calibration'):
                local_config.add_section('camera_calibration')
            old_exposure = local_config.getfloat('camera_calibration', 'exposure', fallback=None)
            local_config.set('camera_calibration', 'exposure', str(exposure))
            with open(config_full_path, 'w') as configfile:
                local_config.write(configfile)

            Logger.info(f"{self.name}: Exposure disimpan: {old_exposure} -> {exposure}")
            if old_exposure is not None and int(old_exposure) != exposure:
                toast(f"Exposure {exposure} disimpan. Kalibrasi candela perlu diulang di exposure ini.", duration=4)
            else:
                toast(f"Exposure {exposure} disimpan.")
        except PermissionError:
            toast("Gagal menyimpan: Izin ditolak. Coba jalankan sebagai administrator.")
        except Exception as e:
            toast(f"Gagal menyimpan exposure: {e}")
            Logger.error(f"{self.name}: Gagal simpan exposure - {e}")
            
    def update_camera_feed(self, dt):
        """Membaca frame dari kamera, memprosesnya, dan menampilkannya di UI."""
        if not self.capture or not self.camera_is_on:
            return
        
        ret, frame = self.capture.read()
        if not ret:
            Logger.warning("Gagal membaca frame dari kamera.")
            return

        processed_frame = self.analyze_frame_for_calibration(frame)
        
        # Konversi frame OpenCV ke tekstur Kivy
        buf = cv2.flip(processed_frame, 0).tobytes()
        texture = Texture.create(size=(frame.shape[1], frame.shape[0]), colorfmt='bgr')
        texture.blit_buffer(buf, colorfmt='bgr', bufferfmt='ubyte')
        self.ids.camera_view.texture = texture

    def load_calibration_values(self):
        """Memuat kalibrasi intensitas dan exposure dari config.ini."""
        try:
            config.read(config_full_path)
            self.INTENSITY_CAL = read_intensity_calibration(config)
            toast("Konfigurasi kalibrasi dimuat.")
            Logger.info(f"{self.name}: Kalibrasi dimuat: {self.INTENSITY_CAL}")
        except Exception as e:
            Logger.warning(f"{self.name}: Kalibrasi [camera_calibration] tidak valid ({e}). Menggunakan nilai default.")
            self.INTENSITY_CAL = dict(DEFAULT_INTENSITY_CAL)

        try:
            self.ROI_SETTINGS = read_roi_settings(config)
        except Exception as e:
            Logger.warning(f"{self.name}: Ukuran ROI tidak valid ({e}). Menggunakan nilai default.")
            self.ROI_SETTINGS = dict(DEFAULT_ROI_SETTINGS)
        self.pixel_history.clear()

        # Exposure mengikuti nilai tersimpan, supaya kondisi kamera sama dengan kalibrasi sebelumnya
        try:
            saved_exposure = config.getfloat('camera_calibration', 'exposure', fallback=-4)
            self.ids.exposure_slider.value = saved_exposure
            self.ids.exposure_label.text = f"Exposure: {int(saved_exposure)}"
        except Exception as e:
            Logger.warning(f"{self.name}: Gagal memuat exposure - {e}")

        self.show_calibration_summary(self.INTENSITY_CAL.get('points'))

    def show_calibration_summary(self, points):
        """Menampilkan ringkasan kalibrasi aktif di panel kanan."""
        try:
            if points:
                self.ids.result_slope.text = f"Kalibrasi tersimpan: [b]{len(points)} titik[/b]"
                self.ids.result_intercept.text = "\n".join(
                    f"{format_cd(cd)} cd" for _px, cd in points)
            else:
                self.ids.result_slope.text = "Kalibrasi tersimpan: - (format lama)"
                self.ids.result_intercept.text = ""
        except KeyError:
            pass

    def convert_pixel_to_candela(self, pixel_value):
        """Mengonversi nilai piksel ke candela menggunakan kalibrasi saat ini."""
        return pixel_to_candela(self.INTENSITY_CAL, pixel_value)

    def get_display_calibration(self):
        """Kalibrasi untuk tampilan live. Data baru langsung dipakai (sebelum disimpan),
        sehingga lampu yang baru dicatat langsung terbaca sesuai nilai kalibratornya:
          - >= 2 titik baru : tabel titik baru
          - 1 titik baru    : skala lurus dari 0 melewati titik itu (cd = piksel x cd0/piksel0)
          - belum ada       : kalibrasi tersimpan
        Mengembalikan (cal, is_preview)."""
        pending = normalize_calibration_points(self.calibration_data)
        if len(pending) >= 2:
            return {'points': pending, 'slope': None, 'intercept': None}, True
        if len(pending) == 1 and pending[0][0] > 0:
            px0, cd0 = pending[0]
            return {'points': None, 'slope': cd0 / px0, 'intercept': 0.0}, True
        return self.INTENSITY_CAL, False

    def analyze_frame_for_calibration(self, frame):
        """Mengukur piksel dengan cara yang SAMA seperti halaman pengujian."""
        gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mean_pixel, beam_center, search_rect = measure_beam_pixel(gray_frame, self.ROI_SETTINGS)

        if mean_pixel is not None:
            self.pixel_history.append(mean_pixel)
            # Nilai stabil = rata-rata beberapa frame terakhir
            self.current_max_val = sum(self.pixel_history) / len(self.pixel_history)
        else:
            self.current_max_val = None

        try:
            # Tampilan hanya candela hasil baca kamera (nilai mentah tidak ditampilkan)
            if self.current_max_val is None:
                self.ids.calibrated_cd_value.text = "- cd"
            elif self.current_max_val >= PIXEL_SATURATION_LEVEL:
                self.ids.calibrated_cd_value.text = "[color=#FF2A2A]KAMERA JENUH - turunkan exposure[/color]"
            else:
                cal, _is_preview = self.get_display_calibration()
                calibrated_cd = pixel_to_candela(cal, self.current_max_val)
                self.ids.calibrated_cd_value.text = f"[b]{format_cd(calibrated_cd)} cd[/b]"
        except KeyError:
            pass # Mencegah error jika UI belum sepenuhnya dimuat

        # Visualisasi: kotak pencarian dan titik terterang (sama seperti halaman pengujian)
        x1, y1, x2, y2 = search_rect
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
        if beam_center is not None:
            cv2.circle(frame, beam_center, 15, (0, 255, 0), 2)
        return frame

    def add_data_point(self):
        """Mencatat pasangan (piksel kamera saat ini, candela dari kalibrator)."""
        try:
            # Candela selalu bilangan bulat; titik/koma dianggap pemisah ribuan ("8.000" = 8000)
            cd_from_calibrator = float(self.ids.candela_input.text.strip().replace('.', '').replace(',', ''))
        except ValueError:
            toast("Input nilai candela harus berupa angka!")
            return

        try:
            if cd_from_calibrator <= 0:
                toast("Nilai candela harus lebih dari 0!")
                return
            if self.current_max_val is None:
                toast("Nilai piksel belum terbaca dari kamera.")
                return
            if self.current_max_val >= PIXEL_SATURATION_LEVEL:
                toast("Kamera jenuh! Turunkan exposure lalu ulangi semua titik.")
                return

            pixel_value = round(self.current_max_val, 1)
            self.calibration_data.append((pixel_value, cd_from_calibrator))

            log_entry = f"Data-{len(self.calibration_data)}: {format_cd(cd_from_calibrator)} cd dicatat\n"
            self.ids.data_log.text += log_entry
            toast(f"Data ke-{len(self.calibration_data)} ditambahkan.")
            self.ids.candela_input.text = ""
        except Exception as e:
            toast(f"Error: {e}")

    def clear_data(self):
        """Membersihkan data kalibrasi yang sudah diinput (kalibrasi tersimpan tidak berubah)."""
        self.calibration_data = []
        try:
            self.ids.data_log.text = ""
            self.ids.candela_input.text = ""
            toast("Data dibersihkan.")
        except KeyError:
            pass

    def calculate_and_save(self):
        points = normalize_calibration_points(self.calibration_data)
        if len(points) < 2:
            toast("Data tidak cukup! Kumpulkan minimal 2 titik dengan nilai piksel berbeda.")
            return

        # Lampu lebih terang (piksel lebih tinggi) harus bernilai candela lebih tinggi
        for (px0, cd0), (px1, cd1) in zip(points, points[1:]):
            if cd1 <= cd0:
                toast(f"Data tidak konsisten: lampu {format_cd(cd1)} cd terbaca lebih terang dari "
                      f"{format_cd(cd0)} cd. Bersihkan data lalu ulangi.", duration=5)
                return

        try:
            # Slope/intercept tetap disimpan sebagai informasi & cadangan format lama
            x_values = np.array([p[0] for p in points])
            y_values = np.array([p[1] for p in points])
            slope, intercept = np.polyfit(x_values, y_values, 1)

            # Buat objek ConfigParser BARU untuk memastikan tidak ada data lama
            local_config = configparser.ConfigParser()
            local_config.read(config_full_path) # Baca seluruh isi file yang ada

            if not local_config.has_section('camera_calibration'):
                local_config.add_section('camera_calibration')

            # Atur nilai baru
            write_calibration_points(local_config, points)  # [kalibrasi_candela] <cd> = <piksel>
            local_config.set('camera_calibration', 'intensity_slope', str(slope))
            local_config.set('camera_calibration', 'intensity_intercept', str(intercept))
            local_config.set('camera_calibration', 'intensity_unit', 'candela')
            current_exposure = int(self.ids.exposure_slider.value)
            local_config.set('camera_calibration', 'exposure', str(current_exposure))

            # Tulis kembali seluruh konfigurasi ke file
            with open(config_full_path, 'w') as configfile:
                local_config.write(configfile)

            # Perbarui nilai internal dan UI
            self.INTENSITY_CAL = {'points': points, 'slope': None, 'intercept': None}
            self.show_calibration_summary(points)

            toast(f"Kalibrasi {len(points)} titik berhasil disimpan!", duration=3)

        except PermissionError:
            toast("Gagal menyimpan: Izin ditolak. Coba jalankan sebagai administrator.")
        except Exception as e:
            toast(f"Gagal menghitung atau menyimpan: {e}")
            Logger.error(f"{self.name}: Gagal kalkulasi/simpan - {e}")

    def exec_navigate_main(self):
        """Fungsi untuk kembali ke menu utama."""
        self.manager.current = 'screen_main'

class RootScreen(ScreenManager):
    pass

# ------------------------------------------------------------------
# Logo perusahaan (pengganti logo TRB) diambil dari database: web_sistem.logo_company (MEDIUMBLOB).
# Disimpan sebagai cache di %LOCALAPPDATA% supaya tetap tampil saat database tidak bisa diakses.
# Kalau database & cache tidak ada, pakai logo bawaan assets/images/logo-trb.png.
# ------------------------------------------------------------------
LOGO_COMPANY_DEFAULT = 'assets/images/logo-trb.png'
LOGO_COMPANY_CACHE_DIR = os.path.join(os.getenv('LOCALAPPDATA') or application_path, 'VIIMS-HeadLampMeter', 'logo')

def _logo_image_ext(data):
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if data[:3] == b'\xff\xd8\xff':
        return '.jpg'
    return None

def get_cached_logo_company():
    """Path logo cache terbaru, atau None kalau belum ada."""
    try:
        files = [os.path.join(LOGO_COMPANY_CACHE_DIR, f) for f in os.listdir(LOGO_COMPANY_CACHE_DIR)
                 if f.startswith('logo_company_')]
        return max(files, key=os.path.getmtime) if files else None
    except OSError:
        return None

def fetch_logo_company():
    """Ambil logo dari database lalu simpan ke cache. Return path file, atau None kalau gagal/kosong."""
    conn = None
    try:
        conn = mysql.connector.connect(host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME, connection_timeout=5)
        cursor = conn.cursor()
        cursor.execute("SELECT logo_company FROM web_sistem WHERE logo_company IS NOT NULL ORDER BY id LIMIT 1")
        row = cursor.fetchone()
        if not row or not row[0]:
            Logger.info("Logo: web_sistem.logo_company kosong, pakai logo bawaan.")
            return None
        data = bytes(row[0])
        ext = _logo_image_ext(data)
        if ext is None:
            Logger.warning("Logo: isi web_sistem.logo_company bukan PNG/JPG, diabaikan.")
            return None

        # Nama file memakai hash isi gambar: kalau logo di database diganti, path berubah
        # sehingga Kivy tidak menampilkan gambar lama dari cache-nya.
        os.makedirs(LOGO_COMPANY_CACHE_DIR, exist_ok=True)
        path = os.path.join(LOGO_COMPANY_CACHE_DIR, f"logo_company_{hashlib.md5(data).hexdigest()[:12]}{ext}")
        if not os.path.exists(path):
            tmp = path + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, path)
        os.utime(path, None)
        for f in os.listdir(LOGO_COMPANY_CACHE_DIR):
            old = os.path.join(LOGO_COMPANY_CACHE_DIR, f)
            if f.startswith('logo_company_') and old != path:
                try:
                    os.remove(old)
                except OSError:
                    pass
        return path
    except Exception as e:
        Logger.warning(f"Logo: gagal ambil logo dari database ({e}), pakai cache/bawaan.")
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

class HeadlampmeterApp(MDApp):
    # Dipakai di semua file .kv: source: app.logo_company
    logo_company = StringProperty(LOGO_COMPANY_DEFAULT)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        Window.bind(on_resize=self.on_window_resize)

    def build(self):
        global window_size_x, window_size_y
        self.theme_cls.colors = colors
        self.theme_cls.primary_palette = "Gray"
        self.theme_cls.accent_palette = "Blue"
        self.theme_cls.theme_style = "Light"
        self.icon = 'assets/images/logo-hlslwt-app.png'

        # Tampilkan logo cache dulu (kalau ada), lalu perbarui dari database di background
        # supaya aplikasi tidak menunggu koneksi database saat dibuka.
        self.logo_company = get_cached_logo_company() or LOGO_COMPANY_DEFAULT
        threading.Thread(target=self._load_logo_company, daemon=True).start()
        window_size_y = Window.size[0]
        window_size_x = Window.size[1]
        self.set_dynamic_fonts(Window.size)

        LabelBase.register(
            name="Orbitron-Regular",
            fn_regular="assets/fonts/Orbitron-Regular.ttf")
        
        LabelBase.register(
            name="Draco",
            fn_regular="assets/fonts/Draco.otf")        

        LabelBase.register(
            name="Recharge",
            fn_regular="assets/fonts/Recharge.otf") 
        
        theme_font_styles.append('H1')
        self.theme_cls.font_styles["H1"] = [
            "Orbitron-Regular", 64, False, 0.15]       

        theme_font_styles.append('H2')
        self.theme_cls.font_styles["H2"] = [
            "Orbitron-Regular", 32, False, 0.15] 
        
        theme_font_styles.append('H4')
        self.theme_cls.font_styles["H4"] = [
            "Recharge", 30, False, 0.15] 

        theme_font_styles.append('H5')
        self.theme_cls.font_styles["H5"] = [
            "Recharge", 20, False, 0.15] 

        theme_font_styles.append('H6')
        self.theme_cls.font_styles["H6"] = [
            "Recharge", 16, False, 0.15] 

        theme_font_styles.append('Subtitle1')
        self.theme_cls.font_styles["Subtitle1"] = [
            "Recharge", 11, False, 0.15] 

        theme_font_styles.append('Body1')
        self.theme_cls.font_styles["Body1"] = [
            "Recharge", 10, False, 0.15] 
        
        theme_font_styles.append('Button')
        self.theme_cls.font_styles["Button"] = [
            "Recharge", 9, False, 0.15] 

        theme_font_styles.append('Caption')
        self.theme_cls.font_styles["Caption"] = [
            "Recharge", 8, False, 0.15]       
        
        Window.fullscreen = 'auto'
        Builder.load_file('main.kv')
        return RootScreen()

    def _load_logo_company(self):
        path = fetch_logo_company()
        if path:
            Clock.schedule_once(lambda dt: setattr(self, 'logo_company', path))

    def on_window_resize(self, window, width, height):
        Logger.info(f"Window size: {width}x{height}")
        self.set_dynamic_fonts((width, height))
        self.refresh_all_fonts()

    def refresh_all_fonts(self):
        if hasattr(self, 'root') and hasattr(self.root, 'screens'):
            for screen in self.root.screens:
                self.refresh_fonts(screen)

    def refresh_fonts(self, widget):
        from kivymd.uix.label import MDLabel
        if isinstance(widget, MDLabel):
            original_style = widget.font_style
            temp_style = "Body1" if original_style != "Body1" else "H6"
            widget.font_style = temp_style
            widget.font_style = original_style
        if hasattr(widget, 'children'):
            for child in widget.children:
                self.refresh_fonts(child)

    def set_dynamic_fonts(self, size):
        try:
            screen_size_x = Window.system_size[0]
            screen_size_y = Window.system_size[1]
        except AttributeError:
            screen_size_x = Window._get_system_size()[0]
            screen_size_y = Window._get_system_size()[1]
        font_size_l = np.array([64, 32, 30, 20, 16, 11, 10, 9, 8])
        scale = min(screen_size_x / 1920, screen_size_y / 1080)
        font_size = np.round(font_size_l * scale, 0)
        Logger.info(f"Font resized: {font_size_l} to {font_size}")
        self.theme_cls.font_styles["H1"] = [
            "Orbitron-Regular", font_size[0], False, 0.15]
        self.theme_cls.font_styles["H2"] = [
            "Orbitron-Regular", font_size[1], False, 0.15]
        self.theme_cls.font_styles["H4"] = [
            "Recharge", font_size[2], False, 0.15]
        self.theme_cls.font_styles["H5"] = [
            "Recharge", font_size[3], False, 0.15]
        self.theme_cls.font_styles["H6"] = [
            "Recharge", font_size[4], False, 0.15]
        self.theme_cls.font_styles["Subtitle1"] = [
            "Recharge", font_size[5], False, 0.15]
        self.theme_cls.font_styles["Body1"] = [
            "Recharge", font_size[6], False, 0.15]
        self.theme_cls.font_styles["Button"] = [
            "Recharge", font_size[7], False, 0.15]
        self.theme_cls.font_styles["Caption"] = [
            "Recharge", font_size[8], False, 0.15]       

        if hasattr(self, 'root'):
            self.refresh_fonts(self.root)

if __name__ == '__main__':
    HeadlampmeterApp().run()
