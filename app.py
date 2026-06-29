import os
import json
import asyncio
import time
from fastapi import FastAPI, Request, File, UploadFile, Form, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.templating import Jinja2Templates
from google import genai
from google.genai import types
import edge_tts
from moviepy import VideoFileClip, AudioFileClip, ColorClip, CompositeVideoClip, concatenate_videoclips

app = FastAPI()
templates = Jinja2Templates(directory="templates")

UPLOAD_DIR = "uploads"
OUTPUT_DIR = "outputs"
TEMP_DIR = "temp_files"

for d in [UPLOAD_DIR, OUTPUT_DIR, TEMP_DIR]:
    os.makedirs(d, exist_ok=True)

def time_to_seconds(t_str):
    try:
        parts = list(map(int, t_str.split(':')))
        return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]
    except: return 0

# [UPDATED] Voice Style အလိုက် Rate နှင့် Pitch ကစားပေးမည့် စနစ်သစ်
async def generate_voiceover(text, output_path, voice_style):
    if voice_style == "thiha_deep":
        # အသံကို ပိုအောသွားစေရန် Pitch ချပြီး၊ ပိုလေးနက်စေရန် ၅% လျှော့ထားပါသည်
        communicate = edge_tts.Communicate(text, "my-MM-ThihaNeural", pitch="-12Hz", rate="-5%")
    elif voice_style == "nilar_fast":
        # ပိုမိုတက်ကြွပြတ်သားစေရန် အရှိန်ကို ၁၅% မြှင့်ထားပါသည်
        communicate = edge_tts.Communicate(text, "my-MM-NilarNeural", rate="+15%", pitch="+2Hz")
    elif voice_style == "nilar_standard":
        communicate = edge_tts.Communicate(text, "my-MM-NilarNeural")
    else: # thiha_standard
        communicate = edge_tts.Communicate(text, "my-MM-ThihaNeural")
        
    await communicate.save(output_path)

def cleanup_project_files(output_path, filename):
    try:
        if os.path.exists(output_path): os.remove(output_path)
        orig_base_name = filename.replace("_final.mp4", "")
        for upload_file in os.listdir(UPLOAD_DIR):
            if upload_file.startswith(orig_base_name):
                os.remove(os.path.join(UPLOAD_DIR, upload_file))
        for temp_file in os.listdir(TEMP_DIR):
            os.remove(os.path.join(TEMP_DIR, temp_file))
        print("[🧹 Storage Cleaned] Cleaned successfully.")
    except Exception as e: print(f"[⚠️ Cleanup Error] {str(e)}")

# ==========================================
# ၄။ ဗီဒီယိုလုပ်ဆောင်ချက် (VOICE STYLE စနစ်ပါဝင်ပြီး)
# ==========================================
async def process_recap_video_with_progress(video_path, output_path, api_key, ratio_option, voice_style, websocket: WebSocket):
    client = genai.Client(api_key=api_key)

    await websocket.send_json({"percent": 10, "status": "ဗီဒီယိုဖိုင်ကို Gemini AI ထံသို့ ပေးပို့နေပါသည်..."})
    video_file = client.files.upload(file=video_path)
    
    await websocket.send_json({"percent": 25, "status": "Gemini AI မှ ဗီဒီယိုကို စတင်လေ့လာနေပါပြီ..."})
    while video_file.state == "PROCESSING":
        await asyncio.sleep(3)
        video_file = client.files.get(name=video_file.name)

    if video_file.state == "FAILED": raise ValueError("AI Video Processing Failed.")

    await websocket.send_json({"percent": 45, "status": "Recap ဇာတ်ညွှန်းကို မြန်မာဘာသာဖြင့် ရေးသားနေပါသည်..."})
    
    prompt = "Analyze this video and create a standard movie recap script in Burmese (မြန်မာဘာသာ). Identify 3 to 4 key scenes, extract their timestamps, and write a matching narration script."
    stable_schema = types.Schema(
        type=types.Type.ARRAY,
        items=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "start": types.Schema(type=types.Type.STRING),
                "end": types.Schema(type=types.Type.STRING),
                "script": types.Schema(type=types.Type.STRING),
            },
            required=["start", "end", "script"],
        ),
    )

    response = client.models.generate_content(
        model="gemini-3.5-flash", contents=[prompt, video_file],
        config={"response_mime_type": "application/json", "response_schema": stable_schema}
    )
    client.files.delete(name=video_file.name)
    json_data = json.loads(response.text.strip())

    full_movie_clip = VideoFileClip(video_path)
    movie_duration = full_movie_clip.duration
    video_clips = []
    total_scenes = len(json_data)

    for index, item in enumerate(json_data):
        scene_num = index + 1
        progress_percent = int(60 + (int(index / total_scenes * 30)))
        await websocket.send_json({"percent": progress_percent, "status": f"ဇာတ်ကွက် ({scene_num}/{total_scenes}) ကို အသံသွင်းပြီး တည်းဖြတ်နေပါသည်..."})

        start_sec = time_to_seconds(item['start'])
        end_sec = time_to_seconds(item['end'])

        if start_sec >= movie_duration: continue
        if end_sec > movie_duration or end_sec <= start_sec: end_sec = movie_duration

        audio_path = f"{TEMP_DIR}/voice_{int(time.time())}_{index}.mp3"
        
        # [UPDATED] ရွေးချယ်လိုက်သော voice_style ကို လှမ်းပေးလိုက်ပါသည်
        await generate_voiceover(item['script'], audio_path, voice_style)

        clip = full_movie_clip.subclipped(start_sec, end_sec)
        audio_clip = AudioFileClip(audio_path)

        x_margin, y_margin = int(clip.size[0] * 0.05), int(clip.size[1] * 0.05)
        clip_cropped = clip.cropped(x1=x_margin, y1=y_margin, x2=clip.size[0] - x_margin, y2=clip.size[1] - y_margin)
        clip_resized = clip_cropped.resized(1.05)

        clip_with_audio = clip_resized.with_audio(audio_clip).with_duration(audio_clip.duration)

        orig_w, orig_h = clip_resized.size
        if ratio_option == "tiktok":
            canvas_w, canvas_h = 1080, 1920
            clip_final = clip_with_audio.resized(width=canvas_w)
        elif ratio_option == "facebook":
            canvas_w, canvas_h = 1080, 1080
            clip_final = clip_with_audio.resized(width=canvas_w)
        else:
            canvas_w, canvas_h = orig_w, orig_h + 200
            clip_final = clip_with_audio

        bg_clip = ColorClip(size=(canvas_w, canvas_h), color=(0, 0, 0)).with_duration(audio_clip.duration)
        movie_centered = clip_final.with_position(('center', 'center'))

        composite_clip = CompositeVideoClip([bg_clip, movie_centered])
        video_clips.append(composite_clip)

    await websocket.send_json({"percent": 95, "status": "ဗီဒီယိုအား နောက်ဆုံးအဆင့် ပေါင်းစပ်ထုတ်လုပ်နေပါပြီ..."})
    final_video = concatenate_videoclips(video_clips, method="compose")
    final_video.write_videofile(output_path, codec="libx264", audio_codec="aac", logger=None)

    await websocket.send_json({"percent": 100, "status": "တည်းဖြတ်ခြင်း ရာနှုန်းပြည့် အောင်မြင်စွာ ပြီးဆုံးပါပြီ။"})

# ==========================================
# ၅။ FASTAPI ROUTERS & WEBSOCKET
# ==========================================
@app.get("/", response_class=HTMLResponse)
async def index_page(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={})

@app.websocket("/ws/progress")
async def websocket_progress(websocket: WebSocket):
    await websocket.accept()
    try:
        data = await websocket.receive_text()
        params = json.loads(data)
        
        filename = params['filename']
        api_key = params['api_key']
        ratio_option = params.get('ratio', 'tiktok')
        voice_style = params.get('voice_style', 'thiha_standard') # [NEW] Voice Style ကို ဖတ်ခြင်း
        
        input_path = os.path.join(UPLOAD_DIR, filename)
        output_filename = f"{os.path.splitext(filename)[0]}_final.mp4"
        output_path = os.path.join(OUTPUT_DIR, output_filename)
        
        await process_recap_video_with_progress(input_path, output_path, api_key, ratio_option, voice_style, websocket)
        await websocket.send_json({"complete": True, "download_url": f"/download/{output_filename}"})
        
    except WebSocketDisconnect: print("[-] Client disconnected.")
    except Exception as e: await websocket.send_json({"error": str(e)})
    finally: await websocket.close()

@app.post("/upload-video")
async def upload_video(video: UploadFile = File(...)):
    orig_name, ext = os.path.splitext(video.filename)
    safe_name = f"{orig_name.replace(' ', '_')}{ext}"
    input_path = os.path.join(UPLOAD_DIR, safe_name)
    with open(input_path, "wb") as buffer:
        buffer.write(await video.read())
    return {"filename": safe_name}

@app.get("/download/{filename}")
async def download_file(filename: str):
    from fastapi import BackgroundTasks
    file_path = os.path.join(OUTPUT_DIR, filename)
    if os.path.exists(file_path):
        bg_tasks = BackgroundTasks()
        bg_tasks.add_task(cleanup_project_files, file_path, filename)
        return FileResponse(file_path, media_type='video/mp4', filename=filename, background=bg_tasks)
    raise HTTPException(status_code=404, detail="File not found.")