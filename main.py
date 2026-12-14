
import network
import time
import machine
import ujson
import urequests
import os
import gc
from machine import Pin, ADC, PWM
from umqtt.simple import MQTTClient

# ==============================
# KONFIGURASI WIFI
# ==============================

WIFI_SSID = "Jheys_Cya"
WIFI_PASSWORD = "JheysPrd"

# ==============================
# KONFIGURASI MQTT
# ==============================

MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883

NIM = "2420304031"

TOPIC_TELEMETRY = "trjt/uas/" + NIM + "/telemetry"
TOPIC_POMPA = "trjt/uas/" + NIM + "/pompa"

CLIENT_ID = "ESP32-UAS-" + NIM

# ==============================
# KONFIGURASI OTA GITHUB
# ==============================

CURRENT_VERSION = "1.0"

GITHUB_USER = "gratia-prd"
GITHUB_REPO = "Penyiraman-IoT"
GITHUB_BRANCH = "main"

BASE_URL = (
    "https://raw.githubusercontent.com/"
    + GITHUB_USER + "/"
    + GITHUB_REPO + "/"
    + GITHUB_BRANCH + "/"
)

VERSION_URL = BASE_URL + "version.txt"
APP_URL = BASE_URL + "main.py"

# ==============================
# KONFIGURASI PIN
# ==============================

soil = ADC(Pin(34))
soil.atten(ADC.ATTN_11DB)

trig = Pin(5, Pin.OUT)
echo = Pin(18, Pin.IN)

led = Pin(2, Pin.OUT)

buzzer = PWM(Pin(19))
buzzer.freq(2000)
buzzer.duty(0)

# Kalibrasi sensor soil moisture
DRY_RAW = 3000
WET_RAW = 1300

# ==============================
# VARIABEL SISTEM
# ==============================

mqtt = None

auto_pump = False
remote_pump_until = None

pump_status = False

last_telemetry = time.ticks_ms()
last_ota = time.ticks_ms()

OTA_INTERVAL = 60000

led_flash_remaining = 0
led_flash_state = 0
last_led_change = time.ticks_ms()

# ==============================
# WIFI
# ==============================

def connect_wifi():

    wifi = network.WLAN(network.STA_IF)
    wifi.active(True)

    if not wifi.isconnected():

        print("Menghubungkan WiFi...")

        wifi.connect(WIFI_SSID, WIFI_PASSWORD)

        while not wifi.isconnected():

            led.value(not led.value())
            time.sleep(0.2)

    led.value(0)

    print("WiFi terhubung")
    print(wifi.ifconfig())

    return wifi


# ==============================
# SENSOR SOIL MOISTURE
# ==============================

def read_soil():

    raw = soil.read()

    moisture = (
        (DRY_RAW - raw)
        / (DRY_RAW - WET_RAW)
    ) * 100

    moisture = max(0, min(100, moisture))

    return round(moisture, 1)


# ==============================
# SENSOR ULTRASONIK
# ==============================

def read_distance():

    trig.value(0)
    time.sleep_us(2)

    trig.value(1)
    time.sleep_us(10)

    trig.value(0)

    try:

        duration = machine.time_pulse_us(
            echo, 1, 30000
        )

        if duration < 0:
            return None

        distance = duration * 0.0343 / 2

        return round(distance, 1)

    except:

        return None


# ==============================
# PERHITUNGAN TINGGI TANAMAN
# ==============================

def read_height():

    distance = read_distance()

    if distance is None:
        return None

    height = 50 - distance

    height = max(0, min(50, height))

    return round(height, 1)


# ==============================
# THRESHOLD DINAMIS
# ==============================

def get_threshold(height):

    if height < 10:

        return 65, 75

    elif height < 20:

        return 55, 65

    elif height < 30:

        return 45, 55

    else:

        return 40, 50


# ==============================
# LOGIKA POMPA OTOMATIS
# ==============================

def automatic_control(moisture, height):

    global auto_pump

    if height is None:
        return auto_pump

    on_limit, off_limit = get_threshold(height)

    if moisture < on_limit:

        auto_pump = True

    elif moisture >= off_limit:

        auto_pump = False

    return auto_pump


# ==============================
# KONTROL POMPA JARAK JAUH
# ==============================

def mqtt_callback(topic, msg):

    global remote_pump_until

    command = msg.decode().strip().upper()

    print("Perintah dashboard:", command)

    if command in ("ON", "1", "TRUE"):

        remote_pump_until = time.ticks_add(
            time.ticks_ms(), 10000
        )

    elif command in ("OFF", "0", "FALSE"):

        remote_pump_until = None


def remote_control():

    global remote_pump_until

    if remote_pump_until is None:
        return False

    if time.ticks_diff(
        remote_pump_until,
        time.ticks_ms()
    ) > 0:

        return True

    remote_pump_until = None

    return False


# ==============================
# OUTPUT POMPA DAN LED
# ==============================

def control_output():

    global pump_status

    remote_active = remote_control()

    pump_status = auto_pump or remote_active

    if pump_status:

        buzzer.duty(1000)

    else:

        buzzer.duty(0)

    # LED menyala terus ketika pompa
    # diaktifkan dari dashboard

    if remote_active:

        led.value(1)

    return remote_active


# ==============================
# POLA LED MQTT
# ==============================

def start_mqtt_led():

    global led_flash_remaining
    global led_flash_state
    global last_led_change

    led_flash_remaining = 8
    led_flash_state = 1

    led.value(1)

    last_led_change = time.ticks_ms()


def update_led(wifi_connected, remote_active):

    global led_flash_remaining
    global led_flash_state
    global last_led_change

    now = time.ticks_ms()

    if remote_active:

        led.value(1)
        return

    if not wifi_connected:

        if time.ticks_diff(
            now, last_led_change
        ) >= 200:

            led.value(not led.value())
            last_led_change = now

        return

    if led_flash_remaining > 0:

        if time.ticks_diff(
            now, last_led_change
        ) >= 250:

            led_flash_state = not led_flash_state

            led.value(led_flash_state)

            led_flash_remaining -= 1

            last_led_change = now

        return

    # Kondisi normal: kedip setiap 1 detik

    if time.ticks_diff(
        now, last_led_change
    ) >= 1000:

        led.value(not led.value())

        last_led_change = now


# ==============================
# KONEKSI MQTT
# ==============================

def connect_mqtt():

    global mqtt

    try:

        mqtt = MQTTClient(
            CLIENT_ID,
            MQTT_BROKER,
            port=MQTT_PORT,
            keepalive=60
        )

        mqtt.set_callback(mqtt_callback)

        mqtt.connect()

        mqtt.subscribe(TOPIC_POMPA)

        print("MQTT terhubung")

        return True

    except Exception as e:

        print("MQTT error:", e)

        mqtt = None

        return False


# ==============================
# PENGIRIMAN TELEMETRY
# ==============================

def send_telemetry(moisture, height):

    if mqtt is None:
        return

    on_limit, off_limit = get_threshold(
        height if height is not None else 0
    )

    data = {

        "nim": NIM,

        "tinggi_tanaman_cm": height,

        "kelembapan": moisture,

        "status_pompa": (
            "ON" if pump_status else "OFF"
        ),

        "threshold_aktif": {

            "on": on_limit,

            "off": off_limit

        }

    }

    try:

        start_mqtt_led()

        mqtt.publish(
            TOPIC_TELEMETRY,
            ujson.dumps(data)
        )

        print("Telemetry:", data)

    except Exception as e:

        print("Publish error:", e)


# ==============================
# OTA GITHUB
# ==============================

def check_ota():

    global CURRENT_VERSION

    try:

        print("Memeriksa OTA...")

        response = urequests.get(VERSION_URL)

        remote_version = response.text.strip()

        response.close()

        print("Versi sekarang:", CURRENT_VERSION)
        print("Versi GitHub:", remote_version)

        if remote_version != CURRENT_VERSION:

            print("Versi baru ditemukan")

            response = urequests.get(APP_URL)

            new_code = response.text

            response.close()

            # Periksa sintaks sebelum mengganti program

            compile(new_code, "main.py", "exec")

            with open("main_new.py", "w") as file:

                file.write(new_code)

            # Ganti program lama dengan program baru

            try:

                os.remove("main.py")

            except OSError:

                pass

            os.rename("main_new.py", "main.py")

            print("OTA berhasil, restart ESP32")

            time.sleep(2)

            machine.reset()

        else:

            print("Program sudah versi terbaru")

    except Exception as e:

        print("OTA gagal:", e)


# ==============================
# PROGRAM UTAMA
# ==============================

def main():

    global last_telemetry
    global last_ota
    global mqtt

    connect_wifi()

    connect_mqtt()

    check_ota()

    last_telemetry = time.ticks_ms()
    last_ota = time.ticks_ms()

    print("Sistem penyiraman aktif")
    print("Versi:", CURRENT_VERSION)

    while True:

        try:

            if not network.WLAN(
                network.STA_IF
            ).isconnected():

                connect_wifi()

            if mqtt is None:

                connect_mqtt()

            else:

                mqtt.check_msg()

            moisture = read_soil()

            height = read_height()

            if height is not None:

                automatic_control(
                    moisture, height
                )

            remote_active = control_output()

            update_led(
                network.WLAN(
                    network.STA_IF
                ).isconnected(),
                remote_active
            )

            now = time.ticks_ms()

            # Telemetry setiap 3 detik

            if time.ticks_diff(
                now, last_telemetry
            ) >= 3000:

                send_telemetry(
                    moisture, height
                )

                last_telemetry = now

            # Pemeriksaan OTA setiap 60 detik

            if time.ticks_diff(
                now, last_ota
            ) >= OTA_INTERVAL:

                check_ota()

                last_ota = time.ticks_ms()

            gc.collect()

            time.sleep_ms(50)

        except Exception as e:

            print("System error:", e)

            time.sleep(2)


main()
