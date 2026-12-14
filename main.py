# ================= TELEGRAM CONFIG (EDIT THESE) =================
#TELEGRAM_BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"
#TELEGRAM_CHAT_ID = "YOUR_CHAT_ID_HERE"
#TELEGRAM_BOT_TOKEN = "8978835833:AAHxt8m9tU0XjRdjcprzYlN5P2tnCAL04RI"
#TELEGRAM_CHAT_ID = "9036934916"
#RECORD_DURATION_SEC = 10
# ================================================================

 #   stream_url_input = ft.TextField(
 #       label="iPhone Camera Stream URL (RTSP / HTTP / Camo Index)",
 #       value="rtsp://aditya:Aditya12@192.168.29.59:8554/live",
 #       hint_text="e.g. rtsp://192.168.29.59:8554/live",
 #  )

import io
import os
import time
import base64
import tempfile
import threading
import av
import requests
import numpy as np
import imageio.v3 as iio
from PIL import Image, ImageDraw
import flet as ft

RECORD_DURATION_SEC = 10


def make_divisible_by_16(frame: np.ndarray) -> np.ndarray:
    """Rounds frame dimensions up to the nearest multiple of 16 using PIL to prevent FFMPEG warnings."""
    h, w = frame.shape[:2]
    new_w = ((w + 15) // 16) * 16
    new_h = ((h + 15) // 16) * 16
    if (w, h) != (new_w, new_h):
        return np.asarray(Image.fromarray(frame).resize((new_w, new_h), Image.Resampling.BILINEAR))
    return frame


def iter_video_frames(source: str):
    """Yields RGB numpy frames from RTSP (TCP first, UDP fallback), HTTP MJPEG, or local webcams."""
    source = source.strip()

    if source.lower().startswith("rtsp://"):
        source = "rtsp://" + source[7:]
    elif source.lower().startswith("http://"):
        source = "http://" + source[7:]
    elif source.lower().startswith("https://"):
        source = "https://" + source[8:]

    # 1. Local Webcam / Camo Virtual Camera index ('0', '1', etc.)
    if source.isdigit():
        for frame in iio.imiter(f"<video{source}>"):
            yield frame
        return

    # 2. RTSP Stream: Try TCP first (more reliable on Wi-Fi), fallback to UDP
    if source.startswith("rtsp://"):
        container = None
        for transport in ("tcp", "udp"):
            try:
                container = av.open(
                    source,
                    options={
                        "rtsp_transport": transport,
                        "analyzeduration": "2000000",
                        "probesize": "2000000",
                    },
                    timeout=15.0,
                )
                break
            except Exception:
                container = None
        if container is None:
            raise ConnectionError(f"Could not negotiate RTSP stream (TCP/UDP) at {source}")
    else:
        # 3. HTTP MJPEG Stream (DroidCam / IP Webcam)
        container = av.open(source, timeout=15.0)

    try:
        for frame in container.decode(video=0):
            yield frame.to_ndarray(format="rgb24")
    finally:
        container.close()


def main(page: ft.Page):
    page.title = "Cam Guard - Runtime Setup"
    page.theme_mode = ft.ThemeMode.DARK
    page.padding = 16
    page.scroll = ft.ScrollMode.AUTO

    is_monitoring = False
    is_recording = False
    reference_arrays = []

    # Load previously saved values from device storage if available, otherwise blank
    saved_url = page.client_storage.get("stream_url") or ""
    saved_token = page.client_storage.get("bot_token") or ""
    saved_chat_id = page.client_storage.get("chat_id") or ""

    # Step 1: Runtime Configuration Inputs (User fills these on screen)
    stream_url_input = ft.TextField(
        label="Video Stream URL *",
        value=saved_url,
        hint_text="e.g. http://192.168.1 or rtsp://...",
        prefix_icon=ft.Icons.VIDEOCAM,
    )

    bot_token_input = ft.TextField(
        label="Telegram Bot Token *",
        value=saved_token,
        hint_text="Paste token from @BotFather",
        password=True,
        can_reveal_password=True,
        prefix_icon=ft.Icons.KEY,
    )

    chat_id_input = ft.TextField(
        label="Telegram Chat ID *",
        value=saved_chat_id,
        hint_text="e.g. 9036934916",
        prefix_icon=ft.Icons.SEND,
    )

    # ROI Sliders (Percentage of frame: 0 to 100)
    roi_left = ft.Slider(min=0, max=90, value=20, divisions=18, label="Left: {value}%")
    roi_right = ft.Slider(min=10, max=100, value=80, divisions=18, label="Right: {value}%")
    roi_top = ft.Slider(min=0, max=90, value=10, divisions=18, label="Top (Detection Zone): {value}%")
    roi_bottom = ft.Slider(min=10, max=100, value=60, divisions=18, label="Bottom: {value}%")

    sensitivity_slider = ft.Slider(
        min=10,
        max=60,
        value=25,
        divisions=10,
        label="Change Threshold: {value}%",
    )

    status_text = ft.Text(
        "Status: Fill details & upload reference image(s)",
        size=15,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.AMBER,
    )
    ref_count_text = ft.Text(
        "Reference Images Uploaded: 0 (Required before start)",
        size=14,
        color=ft.Colors.CYAN,
    )
    preview_image = ft.Image(width=320, height=200, fit=ft.ImageFit.CONTAIN, visible=False)
    log_column = ft.Column(spacing=4)

    def add_log(msg: str):
        ts = time.strftime("%H:%M:%S")
        log_column.controls.insert(0, ft.Text(f"[{ts}] {msg}", size=12))
        if len(log_column.controls) > 12:
            log_column.controls.pop()
        page.update()

    def save_runtime_config(e=None):
        page.client_storage.set("stream_url", stream_url_input.value.strip())
        page.client_storage.set("bot_token", bot_token_input.value.strip())
        page.client_storage.set("chat_id", chat_id_input.value.strip())
        if e is not None:
            add_log("Settings saved on device.")

    def extract_roi_gray(pil_img: Image.Image) -> np.ndarray:
        w, h = pil_img.size
        x1 = int(w * (roi_left.value / 100.0))
        x2 = int(w * (roi_right.value / 100.0))
        y1 = int(h * (roi_top.value / 100.0))
        y2 = int(h * (roi_bottom.value / 100.0))

        if x2 <= x1:
            x2 = min(w, x1 + 10)
        if y2 <= y1:
            y2 = min(h, y1 + 10)

        cropped = pil_img.crop((x1, y1, x2, y2)).resize((120, 120)).convert("L")
        return np.asarray(cropped, dtype=np.float32)

    def draw_roi_preview(pil_img: Image.Image):
        preview = pil_img.copy().resize((320, 200))
        draw = ImageDraw.Draw(preview)
        w, h = preview.size
        x1 = int(w * (roi_left.value / 100.0))
        x2 = int(w * (roi_right.value / 100.0))
        y1 = int(h * (roi_top.value / 100.0))
        y2 = int(h * (roi_bottom.value / 100.0))
        draw.rectangle([x1, y1, x2, y2], outline="red", width=3)

        buf = io.BytesIO()
        preview.save(buf, format="JPEG")
        preview_image.src_base64 = base64.b64encode(buf.getvalue()).decode("utf-8")
        preview_image.visible = True
        page.update()

    def on_files_picked(e: ft.FilePickerResultEvent):
        if not e.files:
            return
        added = 0
        for f in e.files:
            try:
                img = Image.open(f.path)
                roi_arr = extract_roi_gray(img)
                reference_arrays.append(roi_arr)
                draw_roi_preview(img)
                added += 1
            except Exception as ex:
                add_log(f"Error loading {f.name}: {ex}")
        ref_count_text.value = f"Reference Images Uploaded: {len(reference_arrays)}"
        ref_count_text.color = ft.Colors.GREEN if reference_arrays else ft.Colors.CYAN
        add_log(f"Uploaded {added} reference image(s) successfully.")

    file_picker = ft.FilePicker(on_result=on_files_picked)
    page.overlay.append(file_picker)

    def capture_live_baseline(e):
        url = stream_url_input.value.strip()
        if not url:
            stream_url_input.error_text = "Enter Video Stream URL first"
            page.update()
            add_log("Please enter a Video Stream URL before capturing!")
            return
        stream_url_input.error_text = None
        save_runtime_config()
        add_log(f"Connecting to {url}...")
        try:
            frame = next(iter_video_frames(url))
            img = Image.fromarray(frame)
            reference_arrays.append(extract_roi_gray(img))
            draw_roi_preview(img)
            ref_count_text.value = f"Reference Images Uploaded: {len(reference_arrays)}"
            ref_count_text.color = ft.Colors.GREEN
            add_log("Captured live reference frame! Red box shows monitored zone.")
        except Exception as ex:
            add_log(f"Failed to grab camera frame: {ex}")

    def clear_baselines(e):
        reference_arrays.clear()
        preview_image.visible = False
        ref_count_text.value = "Reference Images Uploaded: 0 (Required before start)"
        ref_count_text.color = ft.Colors.CYAN
        add_log("Cleared all reference images.")

    def send_telegram_alert(video_path: str):
        token = bot_token_input.value.strip()
        chat_id = chat_id_input.value.strip()
        try:
            api_url = f"https://telegram.org{token}/sendVideo"
            with open(video_path, "rb") as vid:
                resp = requests.post(
                    api_url,
                    data={
                        "chat_id": chat_id,
                        "caption": "🚨 Alert: Face / posture change detected in monitored zone!",
                    },
                    files={"video": vid},
                    timeout=30,
                )
            if resp.ok:
                add_log("Telegram notification + 10s video sent!")
            else:
                add_log(f"Telegram API error: {resp.text}")
        except Exception as ex:
            add_log(f"Telegram send error: {ex}")

    def record_and_notify(url: str):
        nonlocal is_recording
        if is_recording:
            return
        is_recording = True
        add_log("CHANGE DETECTED! Recording 10s alert clip...")

        temp_mp4 = os.path.join(tempfile.gettempdir(), "posture_alert.mp4")
        frames = []
        start_t = time.time()

        try:
            for frame in iter_video_frames(url):
                clean_frame = make_divisible_by_16(frame)
                frames.append(clean_frame)
                if time.time() - start_t >= RECORD_DURATION_SEC:
                    break
            if frames:
                iio.imwrite(temp_mp4, frames, fps=12)
                send_telegram_alert(temp_mp4)
        except Exception as ex:
            add_log(f"Recording error: {ex}")
        finally:
            is_recording = False

    def monitor_loop():
        url = stream_url_input.value.strip()
        upright_streak = 0
        last_preview_t = 0

        while is_monitoring:
            try:
                for frame in iter_video_frames(url):
                    if not is_monitoring:
                        break
                    if is_recording:
                        time.sleep(0.2)
                        continue

                    pil_img = Image.fromarray(frame)
                    current_roi = extract_roi_gray(pil_img)

                    diffs = [
                        (np.mean(np.abs(current_roi - ref)) / 255.0) * 100.0
                        for ref in reference_arrays
                    ]
                    min_diff = min(diffs) if diffs else 0.0

                    if min_diff > sensitivity_slider.value:
                        upright_streak += 1
                    else:
                        upright_streak = 0

                    if upright_streak >= 3:
                        upright_streak = 0
                        threading.Thread(
                            target=record_and_notify, args=(url,), daemon=True
                        ).start()

                    if time.time() - last_preview_t >= 1.0:
                        draw_roi_preview(pil_img)
                        last_preview_t = time.time()

            except Exception as ex:
                if is_monitoring:
                    add_log(f"Stream interrupted ({ex}). Reconnecting in 3s...")
                    time.sleep(3)

    def validate_inputs() -> bool:
        valid = True
        if not stream_url_input.value.strip():
            stream_url_input.error_text = "Video Stream URL is required"
            valid = False
        else:
            stream_url_input.error_text = None

        if not bot_token_input.value.strip():
            bot_token_input.error_text = "Telegram Bot Token is required"
            valid = False
        else:
            bot_token_input.error_text = None

        if not chat_id_input.value.strip():
            chat_id_input.error_text = "Telegram Chat ID is required"
            valid = False
        else:
            chat_id_input.error_text = None

        if not reference_arrays:
            add_log("Upload at least 1 reference image before starting monitoring!")
            valid = False

        page.update()
        return valid

    def set_inputs_locked(locked: bool):
        stream_url_input.disabled = locked
        bot_token_input.disabled = locked
        chat_id_input.disabled = locked
        upload_btn.disabled = locked
        capture_btn.disabled = locked
        clear_btn.disabled = locked

    def toggle_monitoring(e):
        nonlocal is_monitoring
        if not is_monitoring:
            if not validate_inputs():
                return

            save_runtime_config()
            is_monitoring = True
            set_inputs_locked(True)
            toggle_btn.text = "Stop Monitoring"
            toggle_btn.icon = ft.Icons.STOP
            status_text.value = "Status: Monitoring Active"
            status_text.color = ft.Colors.GREEN
            page.update()
            threading.Thread(target=monitor_loop, daemon=True).start()
        else:
            is_monitoring = False
            set_inputs_locked(False)
            toggle_btn.text = "Start Monitoring"
            toggle_btn.icon = ft.Icons.PLAY_ARROW
            status_text.value = "Status: Stopped"
            status_text.color = ft.Colors.AMBER
            page.update()

    upload_btn = ft.ElevatedButton(
        "Upload Reference Images",
        icon=ft.Icons.UPLOAD_FILE,
        on_click=lambda _: file_picker.pick_files(
            allow_multiple=True,
            file_type=ft.FilePickerFileType.IMAGE,
        ),
    )

    capture_btn = ft.OutlinedButton(
        "Capture from Stream",
        icon=ft.Icons.CAMERA_ALT,
        on_click=capture_live_baseline,
    )

    clear_btn = ft.TextButton(
        "Clear",
        icon=ft.Icons.DELETE_OUTLINE,
        on_click=clear_baselines,
    )

    toggle_btn = ft.ElevatedButton(
        "Start Monitoring",
        icon=ft.Icons.PLAY_ARROW,
        on_click=toggle_monitoring,
    )

    page.add(
        ft.Text("Cam Guard - Setup & Monitor", size=22, weight=ft.FontWeight.BOLD),
        ft.Text("Step 1: Enter Stream & Telegram Details", size=16, weight=ft.FontWeight.BOLD),
        stream_url_input,
        bot_token_input,
        chat_id_input,
        ft.ElevatedButton(
            "Save Details",
            icon=ft.Icons.SAVE,
            on_click=save_runtime_config,
        ),
        ft.Divider(),
        ft.Text("Step 2: Upload Reference Image(s)", size=16, weight=ft.FontWeight.BOLD),
        ft.Row([upload_btn, capture_btn, clear_btn], wrap=True),
        ref_count_text,
        preview_image,
        ft.Divider(),
        ft.Text("Step 3: Detection Zone (ROI) & Sensitivity", size=16, weight=ft.FontWeight.BOLD),
        roi_left,
        roi_right,
        roi_top,
        roi_bottom,
        sensitivity_slider,
        ft.Divider(),
        ft.Row([toggle_btn, status_text], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, wrap=True),
        ft.Text("Activity Log", weight=ft.FontWeight.BOLD),
        log_column,
    )


ft.app(target=main)
