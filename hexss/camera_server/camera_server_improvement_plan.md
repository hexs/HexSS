# Camera Server Manager — แผนปรับปรุงแบบละเอียด

| หัวข้อ | รายละเอียด |
|---|---|
| โปรเจกต์ | `hexss/camera_server` (Flask + OpenCV + Rete.js) |
| วันที่ | 2026-11-30 |
| สถานะ | แผน — ยังไม่ได้ลงมือแก้โค้ดในโปรเจกต์ |
| ที่มาของข้อมูล | อ่านโค้ด `app.py`, `main.js`, `index.html`, `style.css`, `default.json` และภาพหน้าจอที่ส่งมา |
| ข้อจำกัด | ยังไม่ได้รันกับกล้องจริงทั้ง Linux และ Windows ข้อที่ต้องทดสอบก่อนยืนยันมีคำว่า "(ต้องทดสอบ)" กำกับ โค้ดในภาคผนวก A–D, G, H ทดสอบกับ `cv2` จำลอง ส่วน E (JS) และ F (CSS) ตรวจเฉพาะ syntax (ดูหมายเหตุท้ายเอกสาร) |

**วิธีใช้เอกสารนี้:** ปัญหาแต่ละข้อมีรหัส (C = กล้อง, B = backend, F = frontend) งานแต่ละข้อในแผนมีเลขเฟส (เช่น 0.1) และบอกว่าแก้ปัญหารหัสไหน จึงแปลงเป็น issue/task ได้ตรง ๆ

## สารบัญ

1. สรุปสั้น
2. สถานะปัจจุบัน
3. ปัญหาที่พบ
4. ปัญหา Linux ตั้ง 1920×1080 ไม่ได้
5. แนวคิดการออกแบบใหม่
6. แผนเป็นเฟส (P0–P3)
7. สเปก API
8. สเปก Node และแผง Cameras
9. Profile schema v2 และการ migrate
10. โครงสร้างไฟล์ที่เสนอ
11. แผนทดสอบ
12. ความเสี่ยงและทางลด
13. คำถามที่ต้องตัดสินใจ
14. นอกขอบเขตของแผนนี้
15. ภาคผนวก A–H (โค้ด)

---

## 1. สรุปสั้น

- **ปัญหาหลักด้าน UX** — ทุกอย่างต้องทำผ่าน node graph แค่ตั้ง 1920×1080 ก็ต้องลาก Camera + Prop 2 ตัว + Start แล้วต่อสาย 4 เส้นขึ้นไป ไม่มี live preview และไม่เห็นว่ากล้องได้ค่าจริงเท่าไร
- **ปัญหา Linux** — ไม่ได้ตั้ง `FOURCC=MJPG`, ตั้ง WIDTH/HEIGHT แยกกันขณะ thread อ่านภาพวนอยู่, ไม่อ่านค่ากลับมาตรวจ และ `Read` อาจหยิบเฟรมเก่า (ข้อ 4)
- **แนวคิดใหม่** — แยก "ตั้งค่ากล้อง" (แผง Cameras: ฟอร์ม + live preview) ออกจาก "งานอัตโนมัติ" (Flows: Trigger → Set Property → Delay → Read)
- **แผน 4 เฟส** — P0 ความถูกต้อง/เสถียร → P1 UX ที่เห็นผลทันที → P2 จัดโครงสร้าง → P3 ขัดเกลา
- **ควรเริ่มที่ P0 + P1** — แก้ Linux, ได้ live preview และ feedback ต่อ node โดยยังไม่ต้องเปลี่ยนรูปแบบไฟล์ profile

### เปรียบเทียบการใช้งานก่อนและหลังปรับ

| งาน | ตอนนี้ | หลังปรับ |
|---|---|---|
| ตั้ง 1920×1080 แล้วดูภาพ | ลาก Camera, Prop ×2, Start ต่อสาย 4 เส้นขึ้นไป กด Connect แล้วสร้าง Trigger + Read เพื่อดูภาพนิ่ง | เลือกกล้อง → เลือก preset → Apply แล้วเห็น live preview และค่าจริงทันที |
| ถ่ายภาพเมื่อมีคนเรียก API | ลาก Trigger, Prop, Read, Camera แล้วต่อสาย | ลาก Trigger → Read (เลือกกล้องใน dropdown) แล้วกด Copy URL |
| รู้ว่าตั้งค่าสำเร็จหรือไม่ | ไม่มีทางรู้ นอกจากดูภาพ | ✓ / ⚠ / ✗ ที่แต่ละ node และ log แสดง requested เทียบ actual |
| จับภาพวนต่อเนื่อง | ต่อสายจาก node สุดท้ายกลับเข้า Trigger In (ซ่อนอยู่ ไม่มีป้ายบอก) | ติ๊ก Repeat แล้วใส่ interval |
| ทดสอบ flow ที่รันตอนเริ่ม server | ต้อง restart server | กด Run ที่ Trigger ที่ติ๊ก "Run on startup" |

---

## 2. สถานะปัจจุบัน

### 2.1 ไฟล์และหน้าที่

| ส่วน | ไฟล์ | หน้าที่ |
|---|---|---|
| Entry | `__init__.py` | `from .app import run` |
| Backend | `app.py` | Flask app, `CameraManager` (thread อ่านภาพต่อกล้อง), executor ของ flow, routes, `run()` |
| Template | `templates/index.html` | โหลด Vue 2.6.14, Rete 1.4.5, rete-vue-render-plugin 0.2.1, rete-connection-plugin 0.9.0 จาก jsdelivr และฟอนต์ Inter จาก Google Fonts |
| Frontend | `static/js/main.js` | node components 6 ชนิด, autosave, จัดการ profile, drag and drop, ปุ่ม Delete |
| Style | `static/css/style.css` | layout 3 คอลัมน์ (sidebar ซ้าย, canvas, Outputs ขวา) และสีของรายการใน sidebar |
| ข้อมูล | `profiles/*.json` | graph ของ Rete (`id: demo@0.1.0`) เก็บที่ `get_hexss_dir()/config/camera_server/profiles/` ตัวอย่างคือ `default.json` |
| Config | `config/camera_server/cfg.py` | `host` (ค่าเริ่มต้น `0.0.0.0`) และ `port` (ค่าเริ่มต้น `2002`) |

`run()` ตรวจว่ามี server ทำงานอยู่แล้วหรือไม่ (`/api/status`) ถ้า `background=True` จะเปิด subprocess แยก ถ้าเป็น foreground จะรัน `execute_start_node(profile_name)` ก่อน แล้วจึง `app.run(...)`

### 2.2 API ที่มีอยู่

| Method | Path | หน้าที่ | หมายเหตุ |
|---|---|---|---|
| GET | `/` | หน้าเว็บ | |
| GET | `/api/system_info` | os, รายชื่อกล้อง (พร้อมสถานะ connected), รายชื่อ profile | ถ้าไม่มีไฟล์ profile จะคืน `default` |
| POST | `/api/connect/<cam_id>` | เปิดกล้องและเริ่ม thread อ่านภาพ | คืน `success: false` ถ้าเปิดอยู่แล้ว (C-05) |
| POST | `/api/disconnect/<cam_id>` | ปิดกล้อง | |
| GET, POST | `/api/profile/<name>` | โหลด / บันทึก graph | ชื่อถูกกรองเหลือตัวอักษร ตัวเลข `_` และ `-` |
| GET, POST | `/api/execute_trigger/<profile>/<trigger>` | รัน flow ที่เริ่มจาก Trigger | คืนภาพย่อ 320×240 เป็น base64 |
| GET | `/api/image/<cam_id>?quality=` | JPEG ของเฟรมล่าสุด | |
| GET | `/api/video/<cam_id>` | MJPEG stream ประมาณ 30 fps | ต้อง connect ก่อน |
| GET | `/api/status` | health check | ใช้ตรวจว่า server เปิดอยู่แล้วหรือไม่ |
| POST | `/api/shutdown` | ปิด server | ไม่มีการยืนยันตัวตน (B-08) |

### 2.3 Node ที่มีอยู่

| Node | Input | Output | `data` | สิ่งที่ server ทำ |
|---|---|---|---|---|
| Start | ไม่มี | `trigger` | ไม่มี | รันตอน server เริ่ม (เฉพาะ profile ที่ส่งเข้า `run()`) |
| Trigger | `trigger_in` | `trigger_out` | `trigger_name` | จุดเริ่มของ `/api/execute_trigger` |
| Camera | ไม่มี | `cam` | `cam_id`, `cam_name` | อ่านเฉพาะ `cam_id` |
| Prop | `trigger_in`, `cam` | `trigger_out` | `prop_name`, `prop_val` | `cap.set(getattr(cv2, prop_name), float(prop_val))` |
| Delay | `trigger_in` | `trigger_out` | `delay_ms` | `time.sleep` |
| Read | `trigger` (ชื่อไม่เหมือนตัวอื่น), `cam` | `trigger_out` | `output_name` | เก็บเฟรมเต็มใน `outputs[...]` และส่งภาพย่อกลับ |

### 2.4 ลำดับการทำงานของ flow

- `get_execution_path` เดิน DFS ตามสาย `trigger_out` (หรือ `trigger` ถ้าเป็น Start) แล้วแบนเป็นลิสต์ลำดับเดียว ถ้ามีหลายสายออกจาก node เดียวจะรันทีละสายตามลำดับ
- รันเฉพาะ node ชนิด Prop, Read, Delay ส่วน Prop/Read หากล้องจากสาย `cam` ถ้ากล้องยังไม่ connect จะ connect ให้
- `Start` รันเฉพาะตอน server เริ่ม (ก่อน `app.run`) และไม่รัน Read จริง (แค่ connect กล้องและตั้ง Prop)
- `Trigger` รันเมื่อกด Run ในเว็บ หรือเรียก `/api/execute_trigger/<profile>/<trigger_name>` ถ้ามีสายต่อเข้า `trigger_in` ของ Trigger เอง ฝั่งเว็บจะวนเรียกทุก ~100 ms

### 2.5 สิ่งที่เห็นจากภาพหน้าจอ

- node ทุกชนิดสีเดียวกัน (สีเริ่มต้นของ Rete) node ที่ถูกเลือกเป็นสีเหลือง ส่วน sidebar แยกสีตามประเภทไว้แล้ว
- Camera ต่อสายออกไป 5 เส้นเพื่อป้อน Prop/Read ทีละตัว
- ตั้งความละเอียดต้องใช้ Prop 2 ตัว (WIDTH และ HEIGHT) ทั้งใน flow ของ Start และของ Trigger
- รายชื่อกล้องใน sidebar คือ "USB Camera 0 / Webcam 1" ซึ่งเป็นชื่อสำรองของโค้ดเมื่อไม่มี pygrabber ขณะที่ Camera node บน canvas แสดง "USB2.0 HD UVC WebCam" (จาก profile ที่บันทึกไว้) สองที่จึงไม่ตรงกัน
- แผง Outputs แสดงได้เฉพาะภาพนิ่งหลังกด Run

---

## 3. ปัญหาที่พบ

ระดับ: **สูง** = ทำให้ผลผิด / ข้อมูลเสียหาย / ใช้งานหลักไม่ได้ · **กลาง** = ใช้ยากหรือไม่เสถียรในบางกรณี · **ต่ำ** = เล็กน้อย
ข้อมูลทั้งหมดมาจากการอ่านโค้ด ยังไม่ได้รันยืนยันทุกข้อ

### 3.1 กล้องและ Linux (C)

| รหัส | ระดับ | ปัญหา | ตำแหน่งในโค้ด | ผลกระทบ | แก้ใน |
|---|---|---|---|---|---|
| C-01 | สูง | ไม่ได้ตั้ง FOURCC (บน V4L2 มักได้ YUYV) | `CameraManager.connect` | ขอ 1920×1080 ไม่ได้บนกล้อง USB ส่วนใหญ่ | P0 (0.1) |
| C-02 | สูง | ตั้ง WIDTH/HEIGHT แยกกันขณะ thread `read()` วนอยู่ | `set_prop`, `_update_frame` | driver ต่อรองฟอร์แมตระหว่างทาง ได้ค่าไม่ตรง และ set/read ชนกัน | P0 (0.1) |
| C-03 | กลาง | `set_prop` คืน True เสมอ ไม่อ่านค่ากลับ | `set_prop` | ไม่รู้ว่าตั้งสำเร็จจริงหรือไม่ | P0 (0.2) |
| C-04 | สูง | `Read` หยิบเฟรมล่าสุดทันที อาจเป็นเฟรมก่อนการตั้งค่ามีผล | `CameraManager.read` | ภาพที่ได้ขนาด/exposure เก่า ดูเหมือนตั้งไม่ได้ | P0 (0.3) |
| C-05 | กลาง | `connect()` คืน False ถ้าเปิดอยู่แล้ว | `connect`, `toggleConnect` | กล้องถูก auto-connect โดย trigger/Start แต่ปุ่มใน UI กดแล้วสถานะไม่เปลี่ยน | P0 (0.1) |
| C-06 | กลาง | reader วนเร็วไม่มี sleep เมื่อ `read()` ล้มเหลว และ `release()` อาจชนกับ `read()` ที่ยังค้าง (`join` รอแค่ 1 วินาที) | `_update_frame`, `disconnect` | CPU เต็ม หรือ crash ตอนปิดกล้อง (ต้องทดสอบ) | P0 (0.1) |
| C-07 | กลาง | รายชื่อกล้องเป็นชื่อสมมติ และไม่กรอง `/dev/video*` ที่ไม่ใช่ capture | `get_available_cameras` | เลือกกล้องผิดตัว ภาพไม่ขึ้น | P2 (2.4) |

### 3.2 Backend (B)

| รหัส | ระดับ | ปัญหา | ตำแหน่งในโค้ด | ผลกระทบ | แก้ใน |
|---|---|---|---|---|---|
| B-01 | ต่ำ | `"".text` เมื่อ `profile_name` ว่าง | `get_profile_path` | `AttributeError` | P0 (0.5) |
| B-02 | สูง | `execute_trigger` กลืน exception ของแต่ละ node แล้วตอบ `success: true` เสมอ | `execute_trigger` | UI ไม่รู้ว่า node ไหนล้ม | P0 (0.4) |
| B-03 | กลาง | ตรรกะรัน node ซ้ำกัน 2 ที่ (และต่างกันเล็กน้อย) | `execute_trigger`, `execute_start_node` | แก้ที่หนึ่งแล้วลืมอีกที่ | P2 (2.3) |
| B-04 | กลาง | `Read` เก็บภาพเต็มใน `outputs` แต่ไม่มี endpoint อ่านออกไป | `outputs` | โปรแกรมอื่นได้แต่ภาพย่อ 320×240 | P1 (1.3) |
| B-05 | ต่ำ | ภาพย่อบังคับ 320×240 | `execute_trigger` | ภาพ 16:9 บิดเบี้ยว | P0 (0.5) |
| B-06 | กลาง | `generate_frames` วนค้างเมื่อกล้องถูกปิด (ไม่ yield จึงไม่รู้ว่า client หลุด) และไม่มีตัวเลือกขนาด/fps | `generate_frames` | thread ค้างสะสม | P0 (0.5) |
| B-07 | กลาง | ไม่มี lock ตอนรัน trigger | `execute_trigger` | 2 request พร้อมกันทำให้ set/read สลับกัน | P0 (0.4) |
| B-08 | กลาง | bind `0.0.0.0` เป็นค่าเริ่มต้น และ `/api/shutdown` ไม่มี auth | `run`, `shutdown_server` | ใครในเครือข่ายก็ปิด server ได้ | P3 (3.1) |
| B-09 | ต่ำ | ชื่อ socket ไม่สม่ำเสมอ (Start ใช้ `trigger`, Read รับ `trigger`, ตัวอื่นใช้ `trigger_in`/`trigger_out`) | `get_execution_path`, `main.js` | executor ต้องเดาสองชื่อ | P2 (2.1) |
| B-10 | กลาง | startup ใช้ได้ profile เดียว (`default`) และทดสอบ Start จาก UI ไม่ได้ | `run`, `execute_start_node` | ต้อง restart server เพื่อลอง Start | P2 (2.3) |
| B-11 | กลาง | เขียน profile ตรง ๆ ไม่ atomic ไม่มี backup | `save_profile` | ไฟล์ว่าง/เสียถ้า crash กลางเขียน | P0 (0.6) |
| B-12 | ต่ำ | ข้อความ response ปนไทยและอังกฤษ | หลาย route | UI ต้องรับมือหลายภาษา | P2 (2.9) |
| B-13 | ต่ำ | `check_packages` ไม่รวม pygrabber | ต้นไฟล์ `app.py` | Windows ได้รายชื่อกล้องสมมติ ("USB Camera 0 / Webcam 1" ในภาพ) | P2 (2.4) |

### 3.3 Frontend และ UX (F)

| รหัส | ระดับ | ปัญหา | ตำแหน่งในโค้ด | ผลกระทบ | แก้ใน |
|---|---|---|---|---|---|
| F-01 | สูง | ต้องใช้ node graph ทุกอย่าง และเดินสาย Camera ให้ Prop/Read ทุกตัว | ภาพรวม | สายพันกัน (Camera ต่อออก 5 เส้นในภาพ) | P2 (2.2) |
| F-02 | กลาง | node ทุกชนิดสีเดียวกัน และ layout เริ่มต้น (output บน input ล่าง) | CSS ของ Rete | แยกชนิดยาก node สูงและมีช่องว่าง | P1 (1.7) |
| F-03 | สูง | ไม่มี live preview ทั้งที่มี `/api/video` | `main.js` | ต้องกด Run ทุกครั้งเพื่อดูภาพ | P1 (1.1) |
| F-04 | กลาง | Outputs ล้างแล้ววาดใหม่ทุกรอบ และใส่ชื่อ output ลง `innerHTML` โดยไม่ escape | `executeOnce` | กระพริบในโหมดวน และเสี่ยง XSS เมื่อมี import/share profile | P1 (1.3) |
| F-05 | กลาง | สถานะ Camera node เช็คครั้งเดียวตอน `mounted` | `CameraComponent` | แสดง Disconnected ทั้งที่ server เชื่อมไว้แล้ว | P1 (1.4) |
| F-06 | กลาง | โหมดวนซ่อนอยู่ (ต้องต่อสายกลับ Trigger In) และเรียกทั้ง chain ทุก ~100 ms รวม Prop | `runTrigger` | ตั้งความละเอียดซ้ำทุกรอบ | P0 (0.2) และ P1 (1.5) |
| F-07 | กลาง | ค่า Prop/Delay เป็นตัวเลขเท่านั้น ลบช่องจนว่างแล้ว `parseFloat('')` เป็น NaN → JSON เป็น `null` → server `float(None)` ล้มแบบเงียบ | `changeVal` | Prop ทำงานผิดโดยไม่มีแจ้งเตือน | P0 (0.8) |
| F-08 | กลาง | sidebar มี property แค่ 4 ตัว ชื่อ property เปลี่ยนหลังลากไม่ได้ ไม่มี FOURCC/FPS | `index.html`, `PropComponent` | ตั้งค่าที่จำเป็นบางอย่างไม่ได้จาก UI | P1 (1.6) |
| F-09 | กลาง | จัดการ profile ได้แค่สร้างใหม่ ชื่อที่ server กรองไม่ตรงกับชื่อฝั่งเว็บ และ `initSystem` เรียก `updateProfileDropdown()` ก่อนตั้ง `currentProfile = profiles[0]` (ลำดับตามระบบไฟล์) | `createNewProfile`, `initSystem`, `get_profile_path` | dropdown อาจแสดงคนละ profile กับที่โหลดจริง และชื่อไทยที่มีสระ/วรรณยุกต์ลอยถูกตัดทิ้งเพราะ `isalnum()` เป็น False | P2 (2.6) |
| F-10 | สูง | autosave ไม่ปิดระหว่างโหลด/สลับ profile และ `editor.clear()` ถูกเรียกก่อน `fromJSON` | `loadProfileData`, `autoSaveGraph` | ถ้าโหลดล้มเหลว graph ว่างอาจถูกเซฟทับ profile ภายใน ~1 วินาที (ต้องทดสอบ) | P0 (0.7) |
| F-11 | กลาง | โหลด Vue/Rete/ฟอนต์จาก CDN | `index.html` | เครื่องที่ไม่ออกอินเทอร์เน็ตเปิดหน้าไม่ขึ้น | P2 (2.8) |
| F-12 | ต่ำ | ชื่อ trigger ไม่ถูก `encodeURIComponent` และตั้งซ้ำกันได้ | `executeOnce` | URL พังเมื่อมี `/`, `?` หรือช่องว่าง และถ้าชื่อซ้ำ server เลือกตัวแรกเงียบ ๆ | P0 (0.8) |

**รายละเอียด F-10:** `loadProfileData` เรียก `editor.clear()` ก่อน `fromJSON` `clear()` ยิง event `noderemoved` ซึ่งตั้งเวลา autosave (หน่วง 1 วินาที) ไว้ ถ้า `fromJSON` ล้มเหลว (เช่น `id`/เวอร์ชันของ graph ไม่ตรงกับ editor `demo@0.1.0`) editor จะว่าง และ autosave จะเขียนทับ profile ด้วย graph ว่าง นอกจากนี้ฟังก์ชัน `save` อ่านค่า `currentProfile` ตอน timer ยิง ไม่ใช่ตอนสั่งเซฟ และ `switchProfile` ไม่ flush งานที่ค้างอยู่ของ profile เดิมก่อนสลับ การโหลดครั้งแรกตอนเปิดหน้าไม่โดน เพราะ handler ของ editor ถูกผูกหลัง `loadProfileData` ครั้งแรก ปัญหาเกิดตอนสลับหรือสร้าง profile (`createNewProfile` ตั้ง `currentProfile` ใหม่ก่อน `clear()` และไม่ flush งานค้างของ profile เดิมเช่นกัน)

---

## 4. ปัญหา Linux ตั้ง 1920×1080 ไม่ได้

### 4.1 อาการ

บน Windows (DirectShow) ตั้ง 1920×1080 ผ่านปกติ บน Linux (V4L2) ได้ความละเอียดอื่น ค่าที่ได้จริงยังไม่ทราบเพราะโค้ดปัจจุบันไม่อ่านค่ากลับ (C-03) จึงควรเก็บ log `requested` เทียบ `actual` ก่อน (งาน 0.2)

### 4.2 สาเหตุ เรียงตามความน่าจะเป็น

1. **C-01 ไม่ได้ตั้ง FOURCC** — OpenCV V4L2 มักเลือกฟอร์แมตที่ไม่บีบอัด (เช่น YUYV) ก่อน MJPG (ต้องทดสอบ ขึ้นกับเวอร์ชัน OpenCV และกล้อง) ภาพ 1920×1080 แบบ YUYV ใหญ่ 1920 × 1080 × 2 = 4,147,200 ไบต์ต่อเฟรม ที่ 30 fps ต้องใช้ราว 124 MB/s เกินกว่า USB 2.0 ที่ใช้งานจริงได้ประมาณ 30–40 MB/s กล้องจึงมักประกาศ 1080p เฉพาะ MJPG (หรือ YUYV ที่ fps ต่ำมาก เช่น 5 fps) เมื่อขอ 1080p ใน YUYV ไม่ได้ driver จะปัดเป็นขนาดที่ใกล้ที่สุดที่รองรับ ส่วน DirectShow บน Windows เลือก MJPG ให้อัตโนมัติ จึงไม่เจอปัญหานี้
2. **C-02 ลำดับการตั้งค่า** — ตั้ง WIDTH แล้วค่อย HEIGHT แยกกัน ระหว่างที่กว้าง 1920 แต่สูงยังเป็นค่าเดิม driver ต้องเลือกฟอร์แมตที่ใกล้ที่สุดไปก่อน ผลที่ได้ขึ้นกับลำดับและเวอร์ชัน OpenCV (ต้องทดสอบ) และ thread ที่วน `read()` อยู่ทำให้ฟอร์แมตเปลี่ยนกลางสตรีม
3. **C-04 เฟรมเก่า** — ต่อให้ตั้งสำเร็จ `Read` ที่ตามมาทันทีอาจหยิบเฟรมที่ค้างจากก่อนการตั้งค่า ดูเหมือนตั้งไม่ได้
4. **C-03 ไม่อ่านค่ากลับ** — จึงมองไม่เห็นข้อ 1–3

### 4.3 วินิจฉัยบนเครื่อง Linux

```bash
sudo apt install v4l-utils                      # ถ้ายังไม่มี
v4l2-ctl --list-devices                         # ดูว่ากล้องคือ /dev/videoN ตัวไหน
v4l2-ctl -d /dev/video0 --list-formats-ext      # 1920x1080 อยู่ใต้ฟอร์แมตไหน กี่ fps
ffmpeg -f v4l2 -input_format mjpeg -video_size 1920x1080 -i /dev/video0 -frames:v 1 test.jpg
```

| ผลที่เห็น | แปลว่า |
|---|---|
| 1920x1080 อยู่ใต้ `MJPG` เท่านั้น | สาเหตุ C-01 ให้ตั้ง MJPG |
| ไม่มี 1920x1080 เลย | ข้อจำกัดของกล้อง/ฮับ/พอร์ต USB (ลองพอร์ตอื่นหรือ USB 3.0) |
| `ffmpeg` ได้ แต่ OpenCV ไม่ได้ | ปัญหาที่ลำดับการตั้งค่าหรือเฟรมเก่าใน OpenCV (C-02, C-04) |
| เปิด `/dev/video0` ไม่ได้เลย | ตรวจสิทธิ์ (ผู้ใช้อยู่ในกลุ่ม `video` หรือไม่) หรือโปรแกรมอื่นจับกล้องอยู่ |

### 4.4 วิธีแก้ สามชั้น

1. ตั้ง `FOURCC=MJPG` ตอน `connect()` บน Linux ก่อนเริ่ม thread อ่านภาพ (0.1)
2. ตั้ง FOURCC → WIDTH → HEIGHT → FPS เป็นชุดเดียวภายใต้ lock เดียวกับ thread อ่านภาพ (0.1) ทางเลือกที่ทนที่สุดบน V4L2 คือ "Apply = ปิดแล้วเปิดกล้องใหม่พร้อมค่าทั้งหมดก่อนเริ่มสตรีม" ใช้กับปุ่ม Apply ในแผง Cameras (P2)
3. อ่านค่ากลับด้วย `cap.get` เพื่อรายงาน requested เทียบ actual (0.2) และให้ `Read` รอเฟรมที่ใหม่กว่าการตั้งค่าล่าสุดผ่านตัวนับเฟรม (0.3)

โค้ดอยู่ในภาคผนวก A

### 4.5 ข้อควรระวังข้ามแพลตฟอร์ม

- ค่าและหน่วยของ `CAP_PROP_AUTO_EXPOSURE` และ `CAP_PROP_EXPOSURE` ต่างกันตาม backend/กล้อง (เช่น V4L2 มักใช้ 1 = manual, 3 = auto และหน่วย exposure ตาม driver ส่วน DirectShow มักใช้ 0.25 / 0.75 และ exposure เป็นค่าลบแบบ log2 วินาที) จึงควรมี help text ต่อ OS และปุ่ม "อ่านค่าปัจจุบัน" แทนการเดา (ต้องทดสอบกับกล้องจริง)
- กล้องตัวเดียวอาจโผล่หลาย `/dev/videoN` (capture และ metadata) รายชื่อกล้องต้องกรอง (C-07)
- กล้องบางรุ่นไม่รองรับบาง property `cap.set` อาจคืน True แต่ค่าไม่เปลี่ยน จึงต้องอ่านกลับเสมอ

### 4.6 เกณฑ์ผ่านของส่วนนี้

บน Linux กับกล้องที่มี MJPG 1080p: flow `Set Resolution 1920×1080 → Read` ได้ภาพ 1920×1080 ทุกครั้ง log แสดง requested = actual ถ้ากล้องให้ไม่ได้ ต้องแสดง ⚠ พร้อมค่าจริง ไม่ใช่ ✓

---

## 5. แนวคิดการออกแบบใหม่

### 5.1 หลักการ

1. งานง่ายต้องไม่ต้องใช้ graph — ตั้งค่ากล้องด้วยฟอร์ม
2. ผลลัพธ์ต้องมองเห็น — live preview และค่าจริงที่กล้องให้
3. ทุกการกระทำมี feedback — ✓ / ⚠ / ✗ ต่อ node, log, สถานะบันทึก
4. graph ไว้ทำงานอัตโนมัติ — ลำดับการตั้งค่า รอ และจับภาพเมื่อมี Trigger
5. เข้ากันย้อนหลัง — profile และ endpoint เดิมยังใช้ได้

### 5.2 Layout ที่เสนอ (แท็บ Cameras)

```text
+--------------------------------------------------------------------+
| Camera Server   [Profile: default v]  Saved   [Cameras][Flows][API]|
+-------------+-----------------------------------+------------------+
| CAMERAS     | Camera 0 - USB2.0 HD UVC WebCam   | LIVE PREVIEW     |
| * cam0  ON  |                                   | +--------------+ |
| o cam1  off | Resolution [1920x1080 v]          | |              | |
| [Rescan]    | Format     [MJPG v]   FPS [30]    | |   (video)    | |
|             | Exposure   [Auto v]   [---o---]   | |              | |
|             |                                   | +--------------+ |
|             | [Apply]   actual: 1920x1080@30    | 1920x1080 @ 30   |
|             |                                   | LOG              |
|             |                                   | ok  width=1920   |
+-------------+-----------------------------------+------------------+
```

- **แท็บ Cameras** — รายชื่อกล้องจริงทางซ้าย ฟอร์มตั้งค่ากลาง live preview และ log ทางขวา
- **แท็บ Flows** — canvas ของ node (Trigger, Set Property, Set Resolution, Delay, Read) พร้อมช่องค้นหา node ทางซ้าย และ preview/log ทางขวา node ใหม่เป็นแถวเดียว: input ซ้าย output ขวา
- **แท็บ API** — URL ของ Trigger / กล้อง / output ที่ใช้ได้จริงในโปรไฟล์นี้ พร้อมปุ่ม Copy และตัวอย่าง `curl`
- ส่วนหัว — เลือก/จัดการ profile, สถานะบันทึก (Saved / Saving / Error), สถานะ server

### 5.3 node ก่อนและหลัง

| ปัจจุบัน | หลังปรับ | หมายเหตุ |
|---|---|---|
| Camera (node บน canvas) | ย้ายไปแผง Cameras | node เดิมยังอ่านได้ (เข้ากันย้อนหลัง) |
| Prop (WIDTH, HEIGHT, ...) | Set Property + Set Resolution | เลือกกล้องใน dropdown แทนการต่อสาย |
| Start | รวมเข้า Trigger เป็นตัวเลือก "Run on startup" | เหลือ node ชนิดเดียวและกด Run ทดสอบได้ |
| Trigger | Trigger + Repeat/interval + Copy URL + สถานะรอบล่าสุด | ไม่ต้องต่อสายกลับเพื่อวน |
| Read | Read + dropdown กล้อง + รอเฟรมสด | |
| Delay | Delay | ตรวจค่าไม่ให้เป็น NaN |

### 5.4 สิ่งที่คงไว้

- Vue 2 + Rete 1.4.5 (ไม่ย้าย framework ในแผนนี้)
- endpoint เดิมทั้งหมด (เพิ่มใหม่ ไม่ลบของเดิม)
- profile เดิมเปิดได้และรันได้ผลเหมือนเดิม

---

## 6. แผนเป็นเฟส

ขนาดงาน (ประมาณการคร่าว ๆ สำหรับนักพัฒนา 1 คนที่คุ้นกับโค้ด): **S** ไม่เกินครึ่งวัน · **M** ประมาณ 1–2 วัน · **L** ประมาณ 3–5 วัน

| เฟส | เป้าหมาย | ขนาดรวมโดยประมาณ |
|---|---|---|
| P0 | ความถูกต้องและเสถียร (รวมแก้ Linux) | 2–3 วัน |
| P1 | UX ที่เห็นผลทันที | 5–7 วัน |
| P2 | จัดโครงสร้างข้อมูลและโค้ด | ประมาณ 2 สัปดาห์ |
| P3 | ขัดเกลาและความปลอดภัย | ตามความต้องการ |

**ลำดับพึ่งพา:** P1 ใช้ `steps` (0.4) และ `get_state` (0.1) จาก P0 · live preview (1.1) ใช้ `generate_frames` ที่แก้แล้ว (0.5) · แผง Cameras (2.2) ใช้ schema v2 (2.1) และรายชื่อกล้องจริง (2.4)

### P0 — ความถูกต้องและเสถียร

**เป้าหมาย:** แก้ Linux ให้ตั้งความละเอียดได้ ทำให้ผลของทุก node ตรวจสอบได้ และอุดช่องที่ข้อมูลอาจเสียหาย โดยยังไม่เปลี่ยนหน้าตาและรูปแบบไฟล์

| # | งาน | แก้ปัญหา | ไฟล์ | ขนาด |
|---|---|---|---|---|
| 0.1 | `CameraManager`: ตั้ง MJPG ตอน connect (Linux), `apply_settings` เป็นชุดเดียวใต้ lock, `get_state`, connect แบบเรียกซ้ำได้, reader มี sleep เมื่อ read ล้มเหลว, disconnect รอ read ที่ค้างก่อน release (ภาคผนวก A) | C-01, C-02, C-05, C-06 | `app.py` | M |
| 0.2 | `set_prop` คืนผล (`ok`, `skipped`, `requested`, `actual`, `message`) และข้ามถ้าค่าเดิม | C-03, F-06 | `app.py` | S |
| 0.3 | ตัวนับเฟรม `frame_seq` และ `read(fresh=True)` ให้ Read รอเฟรมที่ใหม่กว่าการตั้งค่า | C-04 | `app.py` | S |
| 0.4 | `execute_trigger` คืน `steps[]` ต่อ node ไม่กลืน error และมี lock ตอนรัน (ภาคผนวก B) | B-02, B-07 | `app.py` | M |
| 0.5 | แก้ `"".text`, ภาพย่อรักษาสัดส่วน, `generate_frames` จบเมื่อกล้องถูกปิด (ภาคผนวก C, D) | B-01, B-05, B-06 | `app.py` | S |
| 0.6 | บันทึก profile แบบ atomic พร้อมไฟล์ `.bak` (ภาคผนวก C) | B-11 | `app.py` | S |
| 0.7 | autosave guard ตอนโหลด/สลับ profile (ภาคผนวก E) | F-10 | `main.js` | S |
| 0.8 | Prop/Delay: กัน NaN, `encodeURIComponent` กับชื่อ trigger/profile, เตือนเมื่อชื่อ trigger ซ้ำ | F-07, F-12 | `main.js` | S |

**เกณฑ์ผ่าน (Definition of Done)**

- [ ] บน Linux กับกล้อง MJPG 1080p: Trigger → Prop (W) → Prop (H) → Read ได้ภาพ 1920×1080 ทุกครั้ง 10 รอบติด
- [ ] ถ้ากล้องให้ไม่ได้ response มี `steps[].status = "warn"` พร้อม `requested` และ `actual`
- [ ] โหมดวนที่มี Prop ใน chain ไม่ตั้งซ้ำ (`message` เป็น "unchanged, skipped")
- [ ] `get_profile_path('')` ไม่ throw; ปิดกล้องระหว่างมีคนดู `/api/video` แล้วไม่มี generator ค้าง
- [ ] สลับ profile เร็ว ๆ 20 ครั้ง หรือโหลดไฟล์ที่ `id` ไม่ตรง แล้วไม่มี profile ถูกเขียนทับด้วย graph ว่าง
- [ ] ยิง trigger เดียวกัน 2 request พร้อมกัน ผลไม่ปนกัน

**หมายเหตุ/ความเสี่ยง:** lock ตอนรัน trigger เป็น lock เดียวทั้ง server (ง่ายที่สุด) ถ้ามี Delay ยาว trigger อื่นจะรอ ภายหลังค่อยเปลี่ยนเป็น lock ต่อกล้อง

### P1 — UX ที่เห็นผลทันที

**เป้าหมาย:** เห็นภาพและเห็นผลของการตั้งค่าตลอดเวลา ใช้งานได้ง่ายขึ้นโดยยังใช้ profile รูปแบบเดิม

| # | งาน | แก้ปัญหา | ไฟล์ | ขนาด |
|---|---|---|---|---|
| 1.1 | Live preview ในแผงขวา: เลือกกล้อง, ▶/⏸, คุณภาพ (Low 320 px/10 fps, Medium 640/15, High 1280/30), แสดง `WxH @ fps · fourcc` จริง, badge เหลืองเมื่อ "ขอ 1920×1080 แต่ได้ 640×480" | F-03 | `app.py`, `main.js`, `style.css`, `index.html` | M |
| 1.2 | แสดงผลต่อ node จาก `steps` (✓ / ⚠ / ✗ พร้อม tooltip) และ log panel (เวลา, trigger, ใช้กี่ ms, รายการ step) | B-02 (ฝั่ง UI) | `main.js`, `style.css` | M |
| 1.3 | Outputs: อัปเดต `<img>` เดิมแทนล้างทิ้ง, แสดงเวลาและขนาดภาพ, คลิกเพื่อเปิดภาพเต็ม, escape ชื่อ (ใช้ `textContent`), เพิ่ม `GET /api/output/<name>` | F-04, B-04 | `app.py`, `main.js` | S |
| 1.4 | สถานะกล้องอัปเดตเอง (poll `/api/camera/<id>/state` ทุก 2 วินาทีเฉพาะตอนแท็บมองเห็น) และตัวบอก Saved / Saving / Error | F-05 | `app.py`, `main.js` | S |
| 1.5 | Trigger: checkbox Repeat + interval, ปุ่ม Copy URL, สถานะรอบล่าสุด; เปิดโปรไฟล์เก่าที่มีสายวนเข้า Trigger In ให้ตั้ง Repeat ให้อัตโนมัติ และ Repeat หยุดเองเมื่อผลมี `has_error` | F-06 | `main.js` | S |
| 1.6 | node ใหม่ `Set Resolution` (preset + W/H + FOURCC + FPS) และเพิ่ม property ใน sidebar: FOURCC, FPS, BRIGHTNESS, CONTRAST, SATURATION, GAIN, AUTOFOCUS, FOCUS, ZOOM, AUTO_WB, WB_TEMPERATURE, BUFFERSIZE; Prop รองรับค่าข้อความ (FOURCC) | F-07, F-08 | `main.js`, `index.html` | M |
| 1.7 | สี node/socket ตามประเภท (CSS ล้วน ภาคผนวก F) และ custom node component ให้ input ซ้าย output ขวาในแถวเดียว | F-02 | `style.css`, `main.js` | M |
| 1.8 | แท็บ API: URL ของ Trigger / กล้อง / output ที่มีใน profile นี้ พร้อมปุ่ม Copy และตัวอย่าง `curl` | — | `main.js`, `index.html` | S |

**เกณฑ์ผ่าน**

- [ ] ตั้ง 1920×1080 ได้ด้วย node เดียว (Set Resolution) และเห็น ✓ หรือ ⚠ ทันทีหลังกด Run
- [ ] ถ้ากล้องให้ได้แค่ 640×480 เห็นป้ายเหลืองพร้อมค่าจริง
- [ ] เปิดและปิด live preview ได้ และเมื่อปิดแล้ว connection ของ stream ถูกตัด (server ไม่มี generator ค้าง)
- [ ] สถานะ Camera อัปเดตเองภายใน 3 วินาทีหลัง connect/disconnect จากที่อื่น
- [ ] Repeat ทำงานโดยไม่ต้องต่อสายกลับ และไม่เรียก Prop ซ้ำเมื่อค่าไม่เปลี่ยน
- [ ] Outputs ไม่กระพริบในโหมดวน

**หมายเหตุ/ความเสี่ยง:** สี node และ custom component อาศัยชื่อ class ภายในของ rete-vue-render-plugin ให้ตรวจใน DevTools ก่อน และ lock เวอร์ชันเมื่อย้ายไฟล์ไปไว้ใน `static/vendor/` (2.8)

### P2 — จัดโครงสร้างข้อมูลและโค้ด

**เป้าหมาย:** แยก "ตั้งค่ากล้อง" ออกจาก "flow" จริง ๆ ลดโค้ดซ้ำ และทำให้ใช้งานได้แม้ไม่มีอินเทอร์เน็ต

| # | งาน | แก้ปัญหา | ไฟล์ | ขนาด |
|---|---|---|---|---|
| 2.1 | Profile schema v2 (`cameras` + `flow`) พร้อม `migrate_profile` (อ่านไฟล์เก่าได้) และเปลี่ยนชื่อ socket เป็น `trigger_in`/`trigger_out` (หัวข้อ 9, ภาคผนวก G) | B-09 | `profiles.py` (ใหม่) | M |
| 2.2 | แผง Cameras (ฟอร์ม + Apply + preview) และ node เลือกกล้องด้วย dropdown (`cam_id` ใน node) Camera node บน canvas เลิกใช้แต่ยังอ่านของเก่าได้ | F-01 | `main.js`, `index.html` | L |
| 2.3 | `executor.py` ใช้ร่วม Start/Trigger (แทนโค้ดซ้ำ), รวม Start เข้า Trigger (`run_on_startup`), เลือก profile ที่ใช้ตอน startup | B-03, B-10 | `executor.py` (ใหม่), `app.py` | M |
| 2.4 | รายชื่อกล้องจริง + ปุ่ม Rescan + เก็บ device descriptor (หัวข้อ 2.4.1) | C-07, B-13 | `camera_manager.py` (ใหม่) | M |
| 2.5 | Probe resolutions: ลองขนาดที่ใช้บ่อยแล้วรายงานว่ากล้องรับอะไรได้จริง (คืนค่าเดิมหลังทดสอบ) | — | `camera_manager.py`, `main.js` | S |
| 2.6 | จัดการ profile: rename / duplicate / delete / export / import, จำ profile ล่าสุด, กฎตั้งชื่อเดียวกันทั้งสองฝั่ง (หรือใช้ id ปลอดภัยแล้วเก็บชื่อที่แสดงแยก) | F-09 | `profiles.py`, `main.js` | M |
| 2.7 | แยกโมดูล backend และ JS ตามหัวข้อ 10 | — | หลายไฟล์ | M |
| 2.8 | ย้าย Vue/Rete/plugins และฟอนต์ไปไว้ใน `static/vendor/` | F-11 | `index.html`, `static/vendor/` | S |
| 2.9 | รูปแบบ error เดียวกัน `{"success": false, "code": "...", "message": "..."}` ภาษาเดียวทั้งระบบ | B-12 | `routes/*` | S |

**2.4.1 แนวทางสแกนกล้อง (ต้องทดสอบ)**

- **Linux:** วนอ่าน `/sys/class/video4linux/video*/name` และไฟล์ `index` (ตัว capture หลักของกล้องมักเป็น `index` = 0) แล้วกรองตัวที่เปิดและอ่านเฟรมไม่ได้ เก็บ `path` (`/dev/videoN` และ `/dev/v4l/by-id/...` ถ้ามี) เพื่อให้ชี้กล้องตัวเดิมได้แม้ลำดับเปลี่ยนหลังเสียบใหม่
- **Windows:** ใช้ `pygrabber` (`FilterGraph().get_input_devices()` ซึ่งโค้ดเดิมเรียกอยู่แล้ว) และเพิ่มเข้า `check_packages`
- **macOS:** ใช้ลำดับของ AVFoundation ต้องศึกษาเพิ่มก่อนลงมือ

**เกณฑ์ผ่าน**

- [ ] เปิดเว็บแล้วเห็นรายชื่อกล้องจริง (ชื่อและพาธ) และกด Rescan ได้
- [ ] ตั้งค่าในแผง Cameras → Apply แล้วเห็น preview และค่าจริง restart server แล้วค่ายังอยู่และถูก apply อัตโนมัติ
- [ ] `default.json` ปัจจุบันเปิดได้ และ `steps` ที่ได้เทียบก่อน/หลัง migrate เหมือนกัน
- [ ] Start และ Trigger ใช้ executor เดียวกัน ไม่มีตรรกะรัน node ซ้ำสองที่
- [ ] ปิดอินเทอร์เน็ตแล้วหน้าเว็บโหลดครบ

**หมายเหตุ/ความเสี่ยง:** การ migrate ต้องไม่เขียนทับไฟล์เดิมจนกว่าผู้ใช้บันทึกเอง และมี `.bak` ของ 0.6 รองรับ

### P3 — ขัดเกลาและความปลอดภัย

| # | งาน | แก้ปัญหา | ขนาด |
|---|---|---|---|
| 3.1 | จำกัด `/api/shutdown` เฉพาะ `127.0.0.1` หรือต้องมี token และพิจารณาเปลี่ยน host เริ่มต้น (ถ้า server เข้าถึงได้จากเครือข่ายที่ไม่ไว้ใจ ให้ยกงานนี้ขึ้นมาทำก่อน) | B-08 | S |
| 3.2 | Undo/Redo (`rete-history-plugin`), auto-arrange ตามลำดับ flow, zoom-to-fit, shortcut (ต้องตรวจเวอร์ชัน plugin ที่เข้ากับ Rete 1.4.5) | — | M |
| 3.3 | SSE หรือ WebSocket แทน polling (สถานะกล้อง, log การรัน) | — | M |
| 3.4 | unit test: executor, `migrate_profile`, `get_profile_path`, `CameraManager` กับ `FakeCap` (ภาคผนวก H) | — | M |
| 3.5 | ประเมินย้าย Vue 3 / Rete 2 (Vue 2 หมดอายุซัพพอร์ตแล้วเมื่อปลายปี 2023) เป็นแค่การประเมิน ไม่ใช่ข้อผูกมัด | — | S |

**เกณฑ์ผ่าน**

- [ ] เรียก `/api/shutdown` จากเครื่องอื่นในเครือข่ายแล้วถูกปฏิเสธ
- [ ] undo/redo ย้อนได้อย่างน้อยการเพิ่ม/ลบ node และสาย
- [ ] unit test รันผ่านโดยไม่ต้องมีกล้องจริง

### ลำดับลงมือที่แนะนำ (โดยประมาณ)

| ช่วง | งาน | สิ่งที่ได้ |
|---|---|---|
| สัปดาห์ 1 | P0 | Linux ตั้งความละเอียดได้ และเห็นผลต่อ node |
| สัปดาห์ 2 | P1 (1.1–1.5) | live preview, feedback, Repeat |
| สัปดาห์ 3 | P1 (1.6–1.8) | Set Resolution, สี node, แท็บ API |
| สัปดาห์ 4–5 | P2 | แผง Cameras, schema v2, แยกโมดูล |
| หลังจากนั้น | P3 | ขัดเกลา ความปลอดภัย การทดสอบอัตโนมัติ |

---

## 7. สเปก API

### 7.1 ที่ไม่เปลี่ยน (ยังใช้ได้ตามเดิม)

`GET /`, `GET /api/status`, `POST /api/disconnect/<cam_id>`, `GET /api/image/<cam_id>?quality=`, `GET /api/system_info` (เพิ่มฟิลด์ได้ ไม่ลบ), `GET/POST /api/profile/<name>` (หลัง 2.1 รับและคืนได้ทั้ง v1 และ v2)

### 7.2 ที่เปลี่ยน

| Endpoint | การเปลี่ยนแปลง | เฟส |
|---|---|---|
| `POST /api/connect/<cam_id>` | เรียกซ้ำได้ คืน `success: true` ถ้าเปิดอยู่แล้ว | P0 |
| `GET, POST /api/execute_trigger/<profile>/<trigger>` | เพิ่ม `steps`, `has_error`, `duration_ms` ภาพย่อรักษาสัดส่วน (กว้างสูงสุด 480 px ปรับได้ด้วย `?thumb=`) 404 เมื่อไม่พบ trigger เหมือนเดิม | P0 |
| `GET /api/video/<cam_id>` | เพิ่ม query `w`, `fps`, `quality` และจบ stream เมื่อกล้องถูกปิด | P0/P1 |
| `GET /api/system_info` | เพิ่ม `path` และ `capture` ต่อกล้อง | P2 |

### 7.3 ที่เพิ่มใหม่

| Method | Path | หน้าที่ | เฟส |
|---|---|---|---|
| GET | `/api/camera/<id>/state` | `connected`, `width`, `height`, `fps`, `fourcc`, `frame_seq` | P1 |
| GET | `/api/output/<name>?quality=` | JPEG เต็มความละเอียดของ output ที่ Read เก็บไว้ล่าสุด (404 ถ้ายังไม่มี) | P1 |
| POST | `/api/camera/<id>/settings` | apply `{fourcc, width, height, fps}` คืน requested เทียบ actual | P2 |
| POST | `/api/camera/<id>/probe` | ทดสอบรายการขนาดที่ส่งมา คืนว่ารับได้จริงหรือไม่ แล้วคืนค่าเดิม | P2 |
| GET | `/api/cameras?refresh=1` | รายชื่อกล้องจริง (สแกนใหม่เมื่อมี `refresh`) | P2 |
| POST | `/api/profile/<name>/rename` และ `/duplicate` | body `{"to": "ชื่อใหม่"}` | P2 |
| DELETE | `/api/profile/<name>` | ลบ profile (ย้ายเป็น `.bak`) | P2 |
| GET | `/api/profile/<name>/export` | ดาวน์โหลดไฟล์ profile | P2 |
| POST | `/api/profile/import` | นำเข้าไฟล์ (ตรวจ schema และ escape ชื่อ) | P2 |
| GET | `/api/events` | SSE: สถานะกล้องและ log การรัน | P3 |

### 7.4 รูปแบบผลของ execute_trigger (หลัง 0.4)

```json
{
  "success": true,
  "trigger_executed": "trigger1",
  "has_error": false,
  "duration_ms": 412,
  "steps": [
    {"node_id": "8", "type": "Prop", "status": "ok", "ms": 35,
     "requested": 1920.0, "actual": 1920.0, "message": "CAP_PROP_FRAME_WIDTH: applied"},
    {"node_id": "10", "type": "Prop", "status": "warn", "ms": 41,
     "requested": 1080.0, "actual": 720.0,
     "message": "CAP_PROP_FRAME_HEIGHT: requested 1080, actual 720"},
    {"node_id": "6", "type": "Read", "status": "ok", "ms": 120, "message": "img1: 1280x720"}
  ],
  "images": {"img1": "data:image/jpeg;base64,..."}
}
```

- `status` มี 3 ค่า: `ok`, `warn` (ตั้งได้แต่ค่าจริงไม่ตรงที่ขอ), `error` (exception)
- เมื่อมี `error` ใน step ใด flow จะหยุดที่ step นั้น ส่วน `warn` ไม่หยุด
- `success` ยังหมายถึงหา trigger เจอและรันแล้ว (เข้ากันย้อนหลัง) ส่วนความผิดพลาดดูที่ `has_error`

### 7.5 ตัวอย่างเรียกจากโปรแกรมอื่น

```bash
# รัน trigger
curl -X POST http://127.0.0.1:2002/api/execute_trigger/default/trigger1
# เฟรมล่าสุดของกล้อง 0
curl -o frame.jpg "http://127.0.0.1:2002/api/image/0?quality=90"
# ภาพเต็มของ output ชื่อ img1 (endpoint ใหม่)
curl -o img1.jpg "http://127.0.0.1:2002/api/output/img1"
```

```python
import requests

BASE = "http://127.0.0.1:2002"
r = requests.post(f"{BASE}/api/execute_trigger/default/trigger1", timeout=30).json()
if r["has_error"]:
    bad = [s for s in r["steps"] if s["status"] == "error"]
    raise RuntimeError(bad)
jpeg = requests.get(f"{BASE}/api/output/img1", timeout=10).content
```

---

## 8. สเปก Node และแผง Cameras

### 8.1 Trigger (รวม Start)

| ฟิลด์ใน `data` | ชนิด | ค่าเริ่มต้น | หมายเหตุ |
|---|---|---|---|
| `trigger_name` | string | `trigger1` | ไม่ซ้ำใน profile; อนุญาต a-z A-Z 0-9 `_` `-` เพราะใช้ใน URL |
| `run_on_startup` | bool | false | แทน Start node |
| `repeat` | bool | false | แทนการต่อสายกลับ Trigger In |
| `interval_ms` | int | 100 | ช่วงห่างระหว่างรอบเมื่อ Repeat (ไม่ติดลบ) |

พอร์ต: output `trigger_out` (ไม่มี input) UI: ช่องชื่อ, ปุ่ม Run/Stop, checkbox Repeat และ Run on startup, ปุ่ม Copy URL, สถานะรอบล่าสุด (เวลา, ms, ✓ / ⚠ / ✗)

### 8.2 Set Property

| ฟิลด์ใน `data` | ชนิด | หมายเหตุ |
|---|---|---|
| `cam_id` | int | dropdown ของกล้องที่มี (ค่าเริ่มต้น: กล้องแรกที่ connect) |
| `prop_name` | string | dropdown พร้อมค้นหา เฉพาะชื่อที่ขึ้นต้นด้วย `CAP_PROP_` |
| `prop_val` | number หรือ string | ชนิดตาม property (FOURCC เป็นข้อความ 4 ตัวอักษร) |

พอร์ต: input `trigger_in`, output `trigger_out` ฝั่ง server เรียก `set_prop` → `ok` / `warn` (ค่าจริงไม่ตรง) / `error`; ข้ามถ้าค่าเดิม และตั้งค่าไม่ได้ถ้าช่องค่าว่างหรือไม่ใช่ตัวเลข (UI ต้องแจ้งก่อนเซฟ)

### 8.3 Set Resolution

| ฟิลด์ใน `data` | ชนิด | ค่าเริ่มต้น | หมายเหตุ |
|---|---|---|---|
| `cam_id` | int | กล้องแรก | |
| `width`, `height` | int | 1920, 1080 | เลือกจาก preset (320×240, 640×480, 1280×720, 1920×1080, 2560×1440, 3840×2160) หรือกรอกเอง |
| `fourcc` | string | `MJPG` บน Linux, ว่างบน OS อื่น | ว่าง = ไม่เปลี่ยน |
| `fps` | number | ว่าง | ว่าง = ไม่เปลี่ยน |

ฝั่ง server เรียก `apply_settings` เป็นชุดเดียว ผลเป็น `warn` เมื่อค่าจริงไม่ตรงที่ขอ เหตุผลที่ยังมีเป็น node: สลับความละเอียดระหว่าง flow ได้ เช่น จับภาพ 4K แล้วกลับไป 720p

### 8.4 Delay

`delay_ms` เป็นตัวเลขไม่ติดลบ ถ้าช่องว่างให้คงค่าเดิมและแสดง invalid ไม่ส่ง `null` ไปเซฟ

### 8.5 Read

| ฟิลด์ใน `data` | ชนิด | ค่าเริ่มต้น | หมายเหตุ |
|---|---|---|---|
| `cam_id` | int | กล้องแรก | |
| `output_name` | string | `img1` | ไม่ซ้ำใน profile; ใช้เป็นชื่อใน `/api/output/<name>` |
| `fresh` | bool | true | รอเฟรมที่จับหลังการตั้งค่าล่าสุด |
| `timeout_ms` | int | 2000 | รอเฟรมสดนานสุดเท่านี้ |

### 8.6 แผง Cameras (ต่อกล้อง 1 ตัว)

- สถานะ (Connected / Disconnected), ปุ่ม Connect/Disconnect, ตัวเลือก `auto_connect`
- ฟอร์ม: Resolution (preset + กรอกเอง), Format (MJPG / YUYV / อื่นที่กล้องรายงาน), FPS, Exposure (auto/manual + ค่า), และ accordion สำหรับ property อื่น
- ปุ่ม Apply (แสดง requested เทียบ actual) ปุ่ม "อ่านค่าปัจจุบัน" และปุ่ม Probe
- live preview พร้อมแสดงความละเอียด/fps จริง
- ค่าที่ตั้งเก็บใน `profile.cameras[...]` และ server apply ให้ตอน connect/startup

---

## 9. Profile schema v2 และการ migrate

### 9.1 รูปแบบ

```json
{
  "version": 2,
  "cameras": {
    "0": {
      "device": {"index": 0, "name": "USB2.0 HD UVC WebCam", "path": ""},
      "auto_connect": true,
      "settings": {"fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 30},
      "props": {"CAP_PROP_BRIGHTNESS": 128}
    }
  },
  "flow": {
    "id": "demo@0.1.0",
    "nodes": {}
  }
}
```

- `cameras` — ค่าตั้งต้นของกล้อง (apply ตอน connect/startup) คีย์เป็น index เป็นข้อความ (หัวข้อ 13 ข้อ 1 ถามว่าจะอ้างด้วยชื่อ/พาธแทนหรือไม่)
- `flow` — graph ของ Rete เหมือนเดิม (`nodes` ย่อไว้ในตัวอย่าง)

### 9.2 กฎ migrate v1 → v2

| # | กฎ | หมายเหตุ |
|---|---|---|
| 1 | ถ้ามี `nodes` ที่ root และไม่มี `version` ถือเป็น v1 แล้วห่อเป็น `{"version": 2, "cameras": {...}, "flow": <v1>}` | ไม่แก้ข้อมูลเดิม ทำบนสำเนา |
| 2 | Camera node แต่ละตัวสร้างรายการใน `cameras` (`device.index`, `device.name`) | กล้องที่ซ้ำ index รวมเป็นรายการเดียว |
| 3 | เปลี่ยนชื่อ socket: `Start.outputs.trigger` → `trigger_out` และ `Read.inputs.trigger` → `trigger_in` | Rete เก็บสายซ้ำทั้งสองฝั่ง ต้องแก้ปลายอีกด้านของทุกสายด้วย (ภาคผนวก G) |
| 4 | สายวนเข้า `trigger_in` ของ Trigger → ตั้ง `repeat: true` | ใช้ตอน 1.5 |
| 5 | Prop (WIDTH/HEIGHT/FOURCC/FPS) ใน chain ของ Start → เสนอแปลงเป็น `cameras[...].settings` ผ่านปุ่ม "Migrate" | ไม่ทำอัตโนมัติ เก็บ node เดิมไว้จนผู้ใช้ยืนยัน |
| 6 | ไม่เขียนทับไฟล์เดิมจนกว่าผู้ใช้บันทึกเอง | มี `.bak` ของ 0.6 เป็นตาข่ายนิรภัย |

### 9.3 การเข้ากันย้อนหลังของ executor

ระหว่างช่วงเปลี่ยนผ่าน `resolve_camera` (ภาคผนวก B) ใช้ `cam_id` ใน node ก่อน ถ้าไม่มีจึงตามสาย `cam` ไปหา Camera node แบบ v1 ทำให้ profile เก่าและใหม่รันได้ด้วย executor ตัวเดียว

---

## 10. โครงสร้างไฟล์ที่เสนอ

```plaintext
hexss/camera_server/
├─ __init__.py              # from .app import run
├─ app.py                   # สร้าง Flask app และ run() (เหลือสั้น)
├─ camera_manager.py        # CameraManager, enumerate_cameras, apply_settings, probe
├─ executor.py              # get_execution_path, resolve_camera, run_flow
├─ profiles.py              # load/save (atomic + .bak), migrate_profile, rename/duplicate/delete
├─ routes/
│  ├─ __init__.py           # register_blueprints(app)
│  ├─ cameras.py            # /api/cameras, /api/camera/<id>/..., connect, disconnect, image, video
│  ├─ flows.py              # /api/execute_trigger, /api/output/<name>
│  └─ profiles.py           # /api/profile/...
├─ templates/
│  └─ index.html
└─ static/
   ├─ css/style.css
   ├─ js/
   │  ├─ main.js            # bootstrap เท่านั้น
   │  ├─ api.js             # fetch wrapper และการจัดการ error
   │  ├─ state.js           # currentProfile, loadedProfile, isLoading
   │  ├─ nodes/             # trigger.js, set_property.js, set_resolution.js, delay.js, read.js
   │  └─ ui/                # cameras_panel.js, preview.js, log.js, profiles.js, api_panel.js
   └─ vendor/               # vue, rete, rete-vue-render-plugin, rete-connection-plugin, ฟอนต์
```

- แยกโมดูล (2.7) หลังมี unit test ครอบ executor แล้ว เพื่อย้ายโค้ดได้โดยไม่เปลี่ยนพฤติกรรม
- ใช้ Flask Blueprint ต่อกลุ่ม route และให้ตัวแปรกลาง (`cam_manager`, `outputs`) อยู่ในโมดูลเดียวเพื่อไม่ให้ import วนกัน
- `main.js` ตอนนี้ราว 390 บรรทัดและรวมทุก node ไว้ไฟล์เดียว แยกเป็นไฟล์ต่อ node / ต่อแผง

---

## 11. แผนทดสอบ

### 11.1 ทดสอบด้วยมือกับกล้องจริง

| รหัส | สถานการณ์ | ผลที่ต้องได้ | Windows | Linux |
|---|---|---|---|---|
| T-01 | กล้อง MJPG 1080p: Set Resolution 1920×1080 → Read 10 รอบติด | ได้ภาพ 1920×1080 ทุกรอบ ทุก step เป็น ✓ | ☐ | ☐ |
| T-02 | กล้องที่มีแต่ YUYV: ขอ 1920×1080 | เป็น ⚠ พร้อมค่าจริง ไม่ใช่ error และไม่ค้าง | ☐ | ☐ |
| T-03 | โหมด Repeat ที่ chain มี Prop ค่าเดิม | log เป็น "unchanged, skipped" ภาพไม่กระตุก | ☐ | ☐ |
| T-04 | ยิง trigger เดียวกัน 2 request พร้อมกัน (`curl` คู่) | ผลไม่ปนกัน (request ที่สองรอ) | ☐ | ☐ |
| T-05 | disconnect ระหว่างเปิด live preview | stream จบ ไม่มี thread ค้าง | ☐ | ☐ |
| T-06 | ถอดสาย USB ระหว่างรัน | UI แจ้ง error และ CPU ไม่เต็ม | ☐ | ☐ |
| T-07 | สลับ profile 20 ครั้งเร็ว ๆ สลับกับแก้ node | ไม่มี profile ถูกเขียนทับ (เทียบกับ `.bak`) | ☐ | ☐ |
| T-08 | โหลดไฟล์ที่ `id` ไม่ตรง `demo@0.1.0` | แจ้ง error และไม่เซฟทับ | ☐ | ☐ |
| T-09 | สร้าง profile ชื่อมีช่องว่าง/ภาษาไทย | ชื่อใน dropdown ตรงกับไฟล์จริง | ☐ | ☐ |
| T-10 | ลบค่าในช่อง Prop/Delay | แสดง invalid และไม่เซฟ `null` | ☐ | ☐ |
| T-11 | restart server เมื่อมี trigger ที่ติ๊ก startup (หลัง P2) | รันเอง และกล้องถูก apply ค่า | ☐ | ☐ |
| T-12 | เปิด `default.json` ปัจจุบันหลัง migrate (หลัง 2.1) | `steps` เทียบก่อน/หลังเหมือนกัน | ☐ | ☐ |
| T-13 | ปิดอินเทอร์เน็ตแล้วเปิดหน้าเว็บ (หลัง 2.8) | หน้าโหลดครบ | ☐ | ☐ |
| T-14 | สองกล้องพร้อมกัน (ถ้ามี) | ตั้งค่าและ preview แยกกัน ไม่ปนกัน | ☐ | ☐ |

### 11.2 ข้อมูลที่ควรเก็บเมื่อทดสอบกับกล้องจริง

- รุ่นกล้อง, ชนิดพอร์ต USB, เวอร์ชัน OpenCV (`cv2.__version__`) และ OS/kernel
- ผล `v4l2-ctl --list-formats-ext` ของกล้อง (บน Linux)
- log `requested` เทียบ `actual` ของแต่ละ property ที่ตั้ง
- ผลของปุ่ม Probe (เมื่อมี) เพื่อเทียบกับรายการที่กล้องประกาศ

### 11.3 unit test (ไม่ต้องมีกล้อง)

- `get_execution_path`: เส้นตรง, แตกกิ่ง, สายวนกลับ
- `migrate_profile`: ใช้ `default.json` จริง, ข้อมูลเดิมไม่ถูกแก้, สายสมมาตรทั้งสองฝั่งหลังเปลี่ยนชื่อ socket, ลำดับรันก่อน/หลัง migrate เท่ากัน
- `get_profile_path`: ชื่อว่าง, ชื่อไทย, อักขระพิเศษ, ความพยายามเข้าถึงพาธอื่น (`../`)
- `save_profile_file`: ไม่มี `.tmp` ค้าง, `.bak` เป็นของเดิม
- `CameraManager` กับ `FakeCap` (ภาคผนวก H): MJPG ถูกตั้งตอน connect บน Linux, set/read ไม่ซ้อนกัน (`FakeCap.races == 0`), `read(fresh=True)` ไม่ได้เฟรมเก่า, `set_prop` ข้ามเมื่อค่าเดิม, `connect` เรียกซ้ำได้, `disconnect` ไม่ทิ้ง thread
- `run_flow`: ลำดับ step, สถานะ ok/warn/error, หยุดเมื่อ error, ใช้กับ profile v1 และ v2

---

## 12. ความเสี่ยงและทางลด

| ความเสี่ยง | ผลกระทบ | ทางลด |
|---|---|---|
| พฤติกรรม OpenCV/V4L2 ต่างตามเวอร์ชันและกล้อง | แก้แล้วยังไม่ได้ผลในบางรุ่น | log requested/actual เสมอ, ปุ่ม Probe, ทดสอบอย่างน้อย 2 รุ่นกล้อง, ใช้ "Apply = reconnect" เป็นทางเลือก |
| custom node component และ CSS อาศัยชื่อ class ภายในของ rete-vue-render-plugin | อัปเกรด plugin แล้วหน้าตาพัง | ตรวจใน DevTools, vendor ไว้ที่เวอร์ชันตายตัว (2.8), ครอบด้วย selector `#rete` |
| migrate ทำให้ profile เสียหาย | ผู้ใช้เสียงาน | migrate บนสำเนาในหน่วยความจำ, ไม่เขียนทับจนกว่าผู้ใช้บันทึก, `.bak` (0.6), ทดสอบกับ `default.json` (ภาคผนวก G) |
| lock เดียวทั้ง server ตอนรัน trigger | trigger ช้าลงเมื่อมี Delay ยาว | เริ่มจากแบบง่าย แล้วเปลี่ยนเป็น lock ต่อกล้องเมื่อมีหลายกล้องที่ใช้พร้อมกัน |
| live preview (MJPEG) กิน bandwidth/CPU | server และเครือข่ายช้า | จำกัด `w`, `fps`, `quality`; ปิดเมื่อไม่ได้ดู; ปิดแท็บแล้วตัด connection |
| polling สถานะทุก 2 วินาที | ภาระเพิ่มเมื่อเปิดหลายหน้า | poll เฉพาะตอนแท็บมองเห็น; P3 เปลี่ยนเป็น SSE |
| เปิด server ในเครือข่ายที่ไม่ไว้ใจ (B-08) | ใครก็ปิด server หรือสั่งรัน trigger ได้ | P3 งาน 3.1 ระหว่างนี้ส่ง `host='127.0.0.1'` ให้ `run()` (หรือตั้งใน `cfg.py`) ถ้าไม่ต้องเข้าจากเครื่องอื่น |
| หลายคนแก้ profile เดียวกันพร้อมกัน | คนเขียนทีหลังทับของคนก่อน | ตอนนี้เป็น last write wins ถ้าจำเป็นเพิ่ม `version` ใน profile แล้วปฏิเสธเมื่อเวอร์ชันไม่ตรง |
| Vue 2 / Rete 1.x เป็นเวอร์ชันเก่า | ซัพพอร์ตและช่องโหว่ระยะยาว | บันทึกเป็นหนี้เทคนิค ประเมินที่งาน 3.5 |

---

## 13. คำถามที่ต้องตัดสินใจ

1. **อ้างอิงกล้องด้วยอะไร** — index (ง่าย แต่เปลี่ยนได้หลังเสียบใหม่) หรือชื่อ/พาธ (ทน แต่ต้องสแกนเอง) *ข้อเสนอ:* เก็บทั้งคู่ ใช้ชื่อ/พาธเป็นหลัก และใช้ index เป็น fallback
2. **ยังต้องมี Camera node บน canvas หรือไม่** *ข้อเสนอ:* เลิกใช้ แต่ยังอ่านของเก่าได้
3. **รวม Start เข้ากับ Trigger ได้ไหม** *ข้อเสนอ:* ได้ (`run_on_startup`)
4. **ต้องรองรับ OS ไหนบ้าง** (Windows / Linux / macOS) มีผลกับการสแกนกล้องและข้อความ help ของ property
5. **server เข้าถึงจากเครือข่ายที่ไม่ไว้ใจหรือไม่** ถ้าใช่ ให้ยกงาน 3.1 ขึ้นมาทำก่อน
6. **`execute_trigger` ยังต้องรับ GET หรือไม่** (สะดวกเรียกจากเบราว์เซอร์ แต่เสี่ยงโดน prefetch/crawler ถ้าเปิดสู่เครือข่าย)
7. **ภาษาของ UI และข้อความ error** — ไทย อังกฤษ หรือสลับได้
8. **มีหลายคนแก้ profile เดียวกันพร้อมกันหรือไม่** ถ้ามี ต้องมี versioning ของ profile

---

## 14. นอกขอบเขตของแผนนี้

- บันทึกวิดีโอลงดิสก์ และการซิงก์เวลาหลายกล้อง
- ระบบผู้ใช้/สิทธิ์เต็มรูปแบบ (แผนนี้มีแค่การจำกัด `/api/shutdown` ใน 3.1)
- การประมวลผลภาพ (ฟิลเตอร์, AI)
- การย้าย Vue 3 / Rete 2 (ประเมินใน 3.5 เท่านั้น)

---

## 15. ภาคผนวก (โค้ด)

โค้ดทั้งหมดเป็นร่างสำหรับนำไปแก้ในโปรเจกต์ ไม่ใช่ patch ที่ apply ได้ทันที ชื่อที่ไม่ได้นิยามในบล็อก (เช่น `cam_manager`, `outputs`, `PROFILE_DIR`, `get_backend_api`, `get_available_cameras`, `get_execution_path`) คือของเดิมใน `app.py`

### ภาคผนวก A — `CameraManager` ฉบับปรับปรุง (งาน 0.1 – 0.3)

สิ่งที่เปลี่ยนจากของเดิม: ตั้ง MJPG ตอน connect บน Linux · `connect` เรียกซ้ำได้และมี lock กันซ้อน · `apply_settings` ตั้งค่าเป็นชุดเดียวแล้วคืนค่าจริง · `set_prop` คืน dict และข้ามเมื่อค่าเดิม · มี lock ต่อกล้องกัน `read()` ชนกับ `set()` · มีตัวนับเฟรมให้ `read(fresh=True)` รอเฟรมที่ใหม่กว่าการตั้งค่า · reader ไม่วนเร็วเกินเมื่ออ่านไม่ได้ · `disconnect` รอ `read()` ที่ค้างก่อน release

ผลต่อโค้ดส่วนอื่น: route `/api/connect` เรียกเหมือนเดิม (ได้ `True` เมื่อเปิดอยู่แล้ว) · ผู้เรียก `set_prop` เดิมที่ไม่ใช้ค่าที่คืนยังทำงานได้ · `read(cam_id)` เดิมใช้ได้เหมือนเดิม

```python
import math
import platform
import threading
import time

import cv2

# หลังเปลี่ยนค่า ให้ทิ้ง N เฟรมถัดไป แล้วใช้เฟรมถัดจากนั้น (กัน Read ได้เฟรมเก่า)
SETTLE_FRAMES = 3


def fourcc_to_str(value) -> str:
    v = int(value)
    return ''.join(chr((v >> (8 * i)) & 0xFF) for i in range(4))


class CameraManager:
    def __init__(self):
        self.os_name = platform.system()
        self.api_pref = get_backend_api(self.os_name)                 # ของเดิมใน app.py
        self.available_cameras = get_available_cameras(self.os_name)  # ของเดิมใน app.py
        self.active_caps = {}
        self.latest_frames = {}
        self.threads = {}
        self.running = {}
        self.locks = {}        # cam_id -> RLock กัน read() ชนกับ set()
        self.frame_seq = {}    # cam_id -> จำนวนเฟรมที่จับได้ทั้งหมด
        self.min_seq = {}      # cam_id -> Read(fresh=True) ต้องรอจน frame_seq >= ค่านี้
        self._conn_lock = threading.Lock()   # กัน connect/disconnect ซ้อนกัน

    def get_list(self):
        return [{"id": i, "name": n, "connected": i in self.active_caps}
                for i, n in enumerate(self.available_cameras)]

    def connect(self, cam_id, settings=None):
        """เปิดกล้อง เรียกซ้ำได้ (ถ้าเปิดอยู่แล้วคืน True)
        ถ้าส่ง settings จะ apply ก่อนเริ่ม thread อ่านภาพ"""
        with self._conn_lock:
            if cam_id in self.active_caps:
                return True
            cap = cv2.VideoCapture(cam_id, self.api_pref)
            if not cap.isOpened():
                cap.release()
                return False
            if self.os_name == 'Linux':
                # V4L2: OpenCV มักเลือก YUYV ซึ่งกล้อง USB ให้ 1080p ไม่ได้ จึงขอ MJPG ก่อน
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            self.active_caps[cam_id] = cap
            self.locks[cam_id] = threading.RLock()
            self.frame_seq[cam_id] = 0
            self.min_seq[cam_id] = 0
            self.latest_frames[cam_id] = None
            if settings:
                self.apply_settings(cam_id, **settings)
            self.running[cam_id] = True
            thread = threading.Thread(target=self._update_frame, args=(cam_id, cap), daemon=True)
            self.threads[cam_id] = thread
            thread.start()
            return True

    def _update_frame(self, cam_id, cap):
        lock = self.locks[cam_id]
        # เช็ค identity ของ cap ด้วย กัน thread เก่าวนต่อหลังกล้องถูกเปิดใหม่
        while self.running.get(cam_id, False) and self.active_caps.get(cam_id) is cap:
            with lock:
                ret, frame = cap.read()
            if ret:
                self.latest_frames[cam_id] = frame
                self.frame_seq[cam_id] = self.frame_seq.get(cam_id, 0) + 1
            else:
                time.sleep(0.01)      # กล้องไม่ส่งภาพ อย่าวนเร็วจน CPU เต็ม
            time.sleep(0.001)         # ปล่อยให้ set_prop/apply_settings แทรกเข้ามาได้

    def disconnect(self, cam_id):
        with self._conn_lock:
            cap = self.active_caps.get(cam_id)
            if cap is None:
                return False
            self.running[cam_id] = False
            thread = self.threads.pop(cam_id, None)
            if thread:
                thread.join(timeout=2.0)
            lock = self.locks[cam_id]
            got_lock = lock.acquire(timeout=3.0)   # รอ read() ที่ค้างอยู่จบก่อน release
            try:
                cap.release()
            finally:
                if got_lock:
                    lock.release()
            for table in (self.active_caps, self.latest_frames, self.locks,
                          self.frame_seq, self.min_seq, self.running):
                table.pop(cam_id, None)
            return True

    def get_state(self, cam_id):
        cap = self.active_caps.get(cam_id)
        if cap is None:
            return None
        return {
            'width': int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            'height': int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            'fps': cap.get(cv2.CAP_PROP_FPS),
            'fourcc': fourcc_to_str(cap.get(cv2.CAP_PROP_FOURCC)),
            'frame_seq': self.frame_seq.get(cam_id, 0),
        }

    def apply_settings(self, cam_id, fourcc=None, width=None, height=None, fps=None):
        """ตั้ง FOURCC → WIDTH → HEIGHT → FPS เป็นชุดเดียว แล้วคืนค่าจริงที่กล้องให้"""
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return None
        with lock:
            if fourcc:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc[:4]))
            if width:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            if height:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            if fps:
                cap.set(cv2.CAP_PROP_FPS, float(fps))
            self.min_seq[cam_id] = self.frame_seq.get(cam_id, 0) + SETTLE_FRAMES + 1
            return self.get_state(cam_id)

    def set_prop(self, cam_id, prop_name, prop_val):
        """คืน dict: ok, skipped, requested, actual, message
        ถ้ามีคีย์ actual แต่ ok เป็น False = ตั้งได้แต่ค่าจริงไม่ตรงที่ขอ (warn)"""
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return {'ok': False, 'message': 'camera not connected'}
        prop_id = getattr(cv2, prop_name, None) if str(prop_name).startswith('CAP_PROP_') else None
        if prop_id is None:
            return {'ok': False, 'message': f'unknown property {prop_name!r}'}
        if prop_name == 'CAP_PROP_FOURCC' and isinstance(prop_val, str):
            prop_val = cv2.VideoWriter_fourcc(*prop_val[:4])
        try:
            requested = float(prop_val)
        except (TypeError, ValueError):
            return {'ok': False, 'message': f'invalid value {prop_val!r}'}
        with lock:
            current = cap.get(prop_id)
            if current == requested:
                return {'ok': True, 'skipped': True, 'requested': requested,
                        'actual': current, 'message': 'unchanged, skipped'}
            accepted = cap.set(prop_id, requested)
            actual = cap.get(prop_id)
            self.min_seq[cam_id] = self.frame_seq.get(cam_id, 0) + SETTLE_FRAMES + 1
        matched = math.isclose(actual, requested, rel_tol=1e-3, abs_tol=1e-6)
        return {'ok': bool(accepted) and matched, 'skipped': False,
                'requested': requested, 'actual': actual,
                'message': 'applied' if matched else f'requested {requested:g}, actual {actual:g}'}

    def read(self, cam_id, fresh=False, timeout=2.0):
        """fresh=True: รอจนได้เฟรมที่จับหลังการตั้งค่าล่าสุด (กัน Read ได้เฟรมเก่า)"""
        if fresh:
            deadline = time.monotonic() + timeout
            while (self.frame_seq.get(cam_id, 0) < self.min_seq.get(cam_id, 0)
                   and time.monotonic() < deadline):
                time.sleep(0.01)
        return self.latest_frames.get(cam_id)
```

### ภาคผนวก B — executor ที่รายงานผลต่อ node (งาน 0.4, ต่อยอดเป็น 2.3)

ใช้ร่วมกันได้ทั้ง Trigger และ Start (แทน `execute_start_node` ที่เป็นโค้ดซ้ำ) `resolve_camera` รองรับทั้ง `cam_id` ใน node (v2) และสาย Camera แบบเดิม (v1) นโยบายผิดพลาด: `warn` ไม่หยุด flow ส่วน `error` หยุดที่ step นั้น

```python
import base64
import time

import cv2


def encode_thumbnail(frame, max_width=480, quality=80):
    """ย่อโดยรักษาสัดส่วน (แทน cv2.resize(frame, (320, 240)) เดิม) แล้วแปลงเป็น data URL"""
    h, w = frame.shape[:2]
    if w > max_width:
        frame = cv2.resize(frame, (max_width, int(h * max_width / w)),
                           interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return None
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.tobytes()).decode('ascii')


def resolve_camera(nodes, node):
    """v2: ใช้ cam_id ใน node ก่อน ถ้าไม่มีให้ตามสาย cam ไปหา Camera node แบบ v1"""
    cam_id = node['data'].get('cam_id')
    if cam_id not in (None, ''):
        return int(cam_id)
    conns = node.get('inputs', {}).get('cam', {}).get('connections', [])
    if not conns:
        raise RuntimeError('node has no camera')
    return int(nodes[str(conns[0]['node'])]['data'].get('cam_id', 0))


def run_flow(nodes, entry_id, cam_manager, outputs, thumb_width=480):
    """รัน flow จาก entry_id คืน (steps, images)"""
    steps, images = [], {}
    for node_id in get_execution_path(nodes, entry_id):      # ฟังก์ชันเดิมใน app.py
        node = nodes[node_id]
        ntype = node['name']
        if ntype not in ('Prop', 'Read', 'Delay'):
            continue
        step = {'node_id': node_id, 'type': ntype, 'status': 'ok', 'message': ''}
        t0 = time.monotonic()
        try:
            if ntype == 'Delay':
                ms = float(node['data'].get('delay_ms', 100))
                time.sleep(ms / 1000.0)
                step['message'] = f'delay {ms:g} ms'
            else:
                cam_id = resolve_camera(nodes, node)
                if not cam_manager.connect(cam_id):
                    raise RuntimeError(f'cannot open camera {cam_id}')
                if ntype == 'Prop':
                    prop_name = node['data'].get('prop_name', '')
                    r = cam_manager.set_prop(cam_id, prop_name, node['data'].get('prop_val', 0))
                    step.update(requested=r.get('requested'), actual=r.get('actual'),
                                message=f"{prop_name}: {r['message']}")
                    if r['ok']:
                        step['status'] = 'ok'
                    elif 'actual' in r:
                        step['status'] = 'warn'      # ตั้งได้ แต่ค่าจริงไม่ตรงที่ขอ
                    else:
                        step['status'] = 'error'     # ตั้งไม่ได้เลย (ค่าไม่ถูกต้อง ฯลฯ)
                else:  # Read
                    name = node['data'].get('output_name') or f'img_{node_id}'
                    frame = cam_manager.read(cam_id, fresh=True)
                    if frame is None:
                        raise RuntimeError('no frame')
                    outputs[name] = {'type': 'img', 'value': frame, 'time': time.time()}
                    images[name] = encode_thumbnail(frame, thumb_width)
                    h, w = frame.shape[:2]
                    step['message'] = f'{name}: {w}x{h}'
        except Exception as e:
            step.update(status='error', message=str(e))
        step['ms'] = int((time.monotonic() - t0) * 1000)
        steps.append(step)
        if step['status'] == 'error':
            break
    return steps, images
```

route ที่เรียกใช้ (ข้อความ error ในตัวอย่างเป็นอังกฤษ ตามงาน 2.9):

```python
import json
import os
import threading
import time

_run_lock = threading.Lock()


@app.route('/api/execute_trigger/<profile_name>/<trigger_name>', methods=['POST', 'GET'])
def execute_trigger(profile_name, trigger_name):
    path = get_profile_path(profile_name)
    if not os.path.exists(path):
        return jsonify({"success": False, "message": "profile not found"}), 404
    with open(path, 'r', encoding='utf-8') as f:
        nodes = json.load(f).get('nodes', {})
    entry_id = next((nid for nid, n in nodes.items()
                     if n['name'] == 'Trigger'
                     and n['data'].get('trigger_name', 'trigger1') == trigger_name), None)
    if entry_id is None:
        return jsonify({"success": False, "message": f"trigger not found: {trigger_name}"}), 404
    t0 = time.monotonic()
    with _run_lock:               # กัน 2 request รันพร้อมกันแล้ว set/read สลับกัน
        steps, images = run_flow(nodes, entry_id, cam_manager, outputs)
    return jsonify({
        "success": True,
        "trigger_executed": trigger_name,
        "has_error": any(s['status'] == 'error' for s in steps),
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "steps": steps,
        "images": images,
    })
```

### ภาคผนวก C — แก้ `get_profile_path` และบันทึก profile แบบ atomic (งาน 0.5, 0.6)

`save_profile_file` เขียนไฟล์ชั่วคราวก่อนแล้วสลับชื่อ ถ้า crash กลางทางไฟล์เดิมยังอยู่ครบ และเก็บของเดิมไว้เป็น `.bak` (ไม่ถูกนับเป็น profile เพราะ `system_info` กรองเฉพาะ `.json`)

หมายเหตุเรื่องชื่อไทย: `str.isalnum()` เป็น False สำหรับสระ/วรรณยุกต์ลอยของภาษาไทย (เช่น ไม้โท) ชื่อ profile ภาษาไทยจึงถูกตัดอักขระ ทางแก้ที่เสนอคือใช้ id ที่ปลอดภัยเป็นชื่อไฟล์แล้วเก็บชื่อที่แสดงแยก หรืออนุญาตหมวดอักขระ Letter/Mark/Number ผ่าน `unicodedata` (งาน 2.6) ส่วนบล็อกนี้แก้เฉพาะ `"".text`

```python
import json
import os
import shutil


def get_profile_path(profile_name):
    safe_name = "".join(c for c in (profile_name or '') if c.isalnum() or c in ('_', '-'))
    return os.path.join(PROFILE_DIR, f"{safe_name or 'default'}.json")


def save_profile_file(path, data):
    """เขียนไฟล์ชั่วคราวก่อนแล้วสลับชื่อ (atomic) และเก็บของเดิมเป็น .bak"""
    tmp = f"{path}.tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        shutil.copy2(path, f"{path}.bak")
    os.replace(tmp, path)


@app.route('/api/profile/<profile_name>', methods=['POST'])
def save_profile(profile_name):
    save_profile_file(get_profile_path(profile_name), request.json)
    return jsonify({"success": True})
```

### ภาคผนวก D — MJPEG stream ที่จบเมื่อกล้องถูกปิด (งาน 0.5, 1.1)

เทียบกับของเดิม: จบ generator เมื่อกล้องไม่ได้เชื่อมอยู่ (แก้ thread ค้าง B-06) ส่งเฉพาะเฟรมใหม่ รองรับย่อภาพ (`w`) จำกัด fps และคุณภาพ

```python
import time

import cv2


def generate_frames(cam_id, max_width=None, fps=30.0, quality=80):
    """MJPEG generator: จบเองเมื่อกล้องถูกปิด และส่งเฉพาะเฟรมใหม่"""
    interval = 1.0 / max(1.0, min(float(fps), 60.0))
    params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
    last_seq = -1
    while cam_id in cam_manager.active_caps:       # disconnect แล้วจบ generator ทันที
        seq = cam_manager.frame_seq.get(cam_id, 0)
        frame = cam_manager.read(cam_id)
        if frame is None or seq == last_seq:
            time.sleep(0.01)
            continue
        last_seq = seq
        if max_width and frame.shape[1] > max_width:
            h, w = frame.shape[:2]
            frame = cv2.resize(frame, (int(max_width), int(h * max_width / w)),
                               interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode('.jpg', frame, params)
        if ok:
            yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + buf.tobytes() + b'\r\n')
        time.sleep(interval)


@app.route('/api/video/<int:cam_id>', methods=['GET'])
def video_feed(cam_id):
    if cam_id not in cam_manager.active_caps:
        return jsonify({"success": False, "message": "camera not connected"}), 404
    w = request.args.get('w', type=int)
    fps = request.args.get('fps', default=30.0, type=float)
    quality = max(1, min(100, request.args.get('quality', default=80, type=int)))
    return Response(generate_frames(cam_id, w, fps, quality),
                    mimetype='multipart/x-mixed-replace; boundary=frame')
```

### ภาคผนวก E — autosave guard ใน `main.js` (งาน 0.7)

หลักการ: (1) ไม่เซฟระหว่างโหลดหรือเมื่อยังไม่มี profile ที่โหลดสำเร็จ (2) จับชื่อ profile ตอนสั่งเซฟ และไม่เซฟถ้าสลับ profile ไปแล้ว (3) flush งานค้างของ profile เดิมก่อนสลับ (4) ถ้าโหลดล้มเหลวให้แจ้งเตือนและปิด autosave ไว้จนกว่าจะโหลดสำเร็จ

หมายเหตุ: `createNewProfile` ต้องตั้ง `loadedProfile = name` หลัง `editor.clear()` ก่อนเรียก `autoSaveGraph(true)` และ `showToast` เป็นฟังก์ชันแจ้งเตือนที่ต้องเพิ่มเอง ส่วนการเช็คค่าที่ `editor.fromJSON` คืน ให้ยืนยันกับ Rete 1.4.5 อีกครั้ง

```javascript
let isLoading = false;
let loadedProfile = null;    // ชื่อ profile ที่โหลดสำเร็จและแสดงอยู่ (null = ห้ามเซฟ)
let autoSaveTimeout = null;

async function autoSaveGraph(force = false) {
    if (!editor || isLoading || !loadedProfile) return;
    clearTimeout(autoSaveTimeout);
    const profile = loadedProfile;            // จับชื่อตอนสั่งเซฟ ไม่ใช่ตอน timer ยิง
    const save = () => {
        if (isLoading || loadedProfile !== profile) return;   // สลับ profile แล้ว ห้ามเซฟของใหม่ลงชื่อเก่า
        return fetch(`/api/profile/${encodeURIComponent(profile)}`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(editor.toJSON())
        });
    };
    if (force) {
        await save();
    } else {
        autoSaveTimeout = setTimeout(save, 1000);
    }
}

async function loadProfileData(profileName) {
    await autoSaveGraph(true);       // flush งานค้างของ profile เดิม (ไม่ทำอะไรถ้ายังไม่เคยโหลด)
    isLoading = true;
    loadedProfile = null;            // ปิด autosave จนกว่าจะโหลดสำเร็จ
    clearTimeout(autoSaveTimeout);
    try {
        const res = await fetch(`/api/profile/${encodeURIComponent(profileName)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        editor.clear();
        if (data && Object.keys(data).length > 0) {
            const ok = await editor.fromJSON(data);
            if (!ok) throw new Error('editor.fromJSON failed');
        }
        currentProfile = profileName;
        loadedProfile = profileName;     // โหลดสำเร็จแล้วจึงเปิด autosave
    } catch (err) {
        showToast(`Cannot load profile "${profileName}": ${err.message}`, 'error');
    } finally {
        clearTimeout(autoSaveTimeout);   // ยกเลิก timer ที่ editor.clear() ตั้งไว้
        isLoading = false;
    }
}
```

### ภาคผนวก F — สี node และ socket (งาน 1.7)

สีตรงกับที่ sidebar ใช้อยู่แล้วใน `style.css` ชื่อ socket ในโค้ดเดิมคือ `Trigger` และ `Camera Instance` จึงคาดว่า class เป็น `.socket.trigger` และ `.socket.camera-instance` ให้ยืนยันใน DevTools ก่อนใช้ เพราะชื่อ class มาจาก rete-vue-render-plugin

```css
/* สีตามประเภท node ให้ตรงกับ sidebar
   Rete ใส่ชื่อ node (kebab-case) เป็น class เช่น .node.prop
   ใช้ #rete นำหน้าเพื่อให้ specificity สูงกว่า style เริ่มต้นของ plugin */
#rete .node.camera                  { background: #10b981; border-color: #059669; }
#rete .node.prop,
#rete .node.set-resolution          { background: #0ea5e9; border-color: #0284c7; }
#rete .node.read,
#rete .node.delay                   { background: #64748b; border-color: #475569; }
#rete .node.start,
#rete .node.trigger                 { background: #8b5cf6; border-color: #7c3aed; }
#rete .node.selected                { background: #fbbf24; border-color: #d97706; }

/* socket: สายสั่งงาน (trigger) กับสายกล้อง (camera) ต่างสี */
#rete .socket.trigger               { background: #8b5cf6; }
#rete .socket.camera-instance       { background: #10b981; }

/* ผลการรันต่อ node (งาน 1.2) เพิ่ม/ลบ class นี้จาก steps */
#rete .node.run-ok                  { box-shadow: 0 0 0 3px #22c55e; }
#rete .node.run-warn                { box-shadow: 0 0 0 3px #f59e0b; }
#rete .node.run-error               { box-shadow: 0 0 0 3px #ef4444; }
```

### ภาคผนวก G — migrate profile และ `get_execution_path` แบบง่าย (งาน 2.1)

`migrate_profile` ทำงานบนสำเนา ไม่แก้ข้อมูลเดิม และตั้ง `auto_connect: False` เพื่อให้พฤติกรรมเหมือนเดิม (v1 เปิดกล้องเมื่อมีการใช้ ไม่ได้เปิดตอน startup) การเปลี่ยนชื่อ socket ต้องแก้ปลายสายทั้งสองฝั่ง เพราะ Rete เก็บทุกสายซ้ำที่ output ของต้นทางและ input ของปลายทาง หลัง migrate ใช้ `get_execution_path_v2` ที่ไม่ต้องเดาชื่อ socket และกันวนกลับมาที่จุดเริ่ม

```python
import copy

# ชื่อ socket ที่ไม่สม่ำเสมอ -> มาตรฐาน trigger_in / trigger_out
SOCKET_RENAMES = {
    ('Start', 'outputs', 'trigger'): 'trigger_out',
    ('Read', 'inputs', 'trigger'): 'trigger_in',
}


def _rename_sockets(flow):
    nodes = flow.get('nodes', {})
    for nid, node in nodes.items():
        for (ntype, side, old), new in SOCKET_RENAMES.items():
            if node.get('name') != ntype or old not in node.get(side, {}):
                continue
            node[side][new] = node[side].pop(old)
            # Rete เก็บสายซ้ำทั้งสองฝั่ง จึงต้องแก้ปลายอีกด้านของทุกสายด้วย
            for conn in node[side][new]['connections']:
                other = nodes[str(conn['node'])]
                if side == 'outputs':                       # เราเป็นต้นทาง
                    other_port = other['inputs'][conn['input']]
                    back_field = 'output'                   # ปลายทางจำชื่อ output ของเรา
                else:                                       # เราเป็นปลายทาง
                    other_port = other['outputs'][conn['output']]
                    back_field = 'input'                    # ต้นทางจำชื่อ input ของเรา
                for back in other_port['connections']:
                    if str(back['node']) == str(nid) and back[back_field] == old:
                        back[back_field] = new


def migrate_profile(data):
    """รับ profile เก่า (graph ของ Rete ตรง ๆ) คืน schema v2 โดยไม่แก้ข้อมูลเดิม"""
    if not data:
        return {'version': 2, 'cameras': {}, 'flow': {}}
    if data.get('version') == 2:
        return data
    flow = copy.deepcopy(data)
    _rename_sockets(flow)
    cameras = {}
    for node in flow.get('nodes', {}).values():
        if node.get('name') == 'Camera':
            idx = int(node['data'].get('cam_id', 0))
            cameras.setdefault(str(idx), {
                'device': {'index': idx, 'name': node['data'].get('cam_name', ''), 'path': ''},
                'auto_connect': False,
                'settings': {},
                'props': {},
            })
    return {'version': 2, 'cameras': cameras, 'flow': flow}


def get_execution_path_v2(nodes, start_id):
    """เวอร์ชันง่ายหลัง migrate: ใช้ trigger_out อย่างเดียว และกันวนกลับมาที่จุดเริ่ม"""
    path, visited = [], {str(start_id)}

    def walk(node_id):
        conns = nodes[node_id].get('outputs', {}).get('trigger_out', {}).get('connections', [])
        for conn in conns:
            nxt = str(conn['node'])
            if nxt in visited or nxt not in nodes:
                continue
            visited.add(nxt)
            path.append(nxt)
            walk(nxt)

    walk(str(start_id))
    return path
```

### ภาคผนวก H — กล้องจำลองสำหรับทดสอบ (งาน 3.4)

`FakeCap` จำลองกล้อง USB ทั่วไป: YUYV ได้ไม่เกิน 1280×720, MJPG ได้ถึง 1920×1080, ขอขนาดที่ไม่รองรับแล้วถูกปัดไปขนาดที่ใกล้ที่สุด และหลังเปลี่ยนขนาดจะมีเฟรมเก่าค้าง 3 เฟรม มีตัวนับ `races` ไว้ตรวจว่า `read()` ไม่ซ้อนกับ `set()` (ถ้า lock ถูกต้องต้องเป็น 0) ใช้ได้โดยแทน `cv2.VideoCapture` ด้วยคลาสนี้ (เช่น `monkeypatch.setattr(cv2, 'VideoCapture', FakeCap)`)

```python
import time

import cv2


def _fourcc(code):
    return cv2.VideoWriter_fourcc(*code)


class FakeFrame:
    def __init__(self, width, height):
        self.shape = (height, width, 3)


class FakeCap:
    SUPPORTED = {
        'YUYV': [(640, 480), (1280, 720)],
        'MJPG': [(640, 480), (1280, 720), (1920, 1080)],
    }
    races = 0        # จำนวนครั้งที่ read() เริ่มขณะ set() ยังทำงานอยู่

    def __init__(self, index=0, api=None):
        self.fourcc = 'YUYV'
        self.width, self.height = 640, 480
        self.req = [640, 480]
        self.fps = 30.0
        self.props = {}
        self.stale = 0
        self.old_size = (640, 480)
        self.busy = False
        self.released = False

    def isOpened(self):
        return not self.released

    def release(self):
        self.released = True

    def _negotiate(self):
        sizes = self.SUPPORTED[self.fourcc]
        best = min(sizes, key=lambda s: abs(s[0] - self.req[0]) + abs(s[1] - self.req[1]))
        if best != (self.width, self.height):
            self.old_size = (self.width, self.height)
            self.width, self.height = best
            self.stale = 3

    def set(self, prop, value):
        self.busy = True
        try:
            time.sleep(0.001)
            if prop == cv2.CAP_PROP_FOURCC:
                for name in self.SUPPORTED:
                    if int(value) == _fourcc(name):
                        self.fourcc = name
                        self._negotiate()
                        return True
                return False
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                self.req[0] = int(value)
                self._negotiate()
            elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                self.req[1] = int(value)
                self._negotiate()
            elif prop == cv2.CAP_PROP_FPS:
                self.fps = float(value)
            else:
                self.props[prop] = float(value)
            return True
        finally:
            self.busy = False

    def get(self, prop):
        table = {
            cv2.CAP_PROP_FOURCC: float(_fourcc(self.fourcc)),
            cv2.CAP_PROP_FRAME_WIDTH: float(self.width),
            cv2.CAP_PROP_FRAME_HEIGHT: float(self.height),
            cv2.CAP_PROP_FPS: self.fps,
        }
        return table.get(prop, self.props.get(prop, 0.0))

    def read(self):
        if self.busy:
            FakeCap.races += 1
        time.sleep(0.003)
        if self.stale > 0:
            self.stale -= 1
            return True, FakeFrame(*self.old_size)
        return True, FakeFrame(self.width, self.height)


def demo():
    """เห็นปัญหาแบบเดิมและวิธีแก้โดยไม่ต้องมีกล้อง"""
    old = FakeCap()
    old.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    old.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
    print('แบบเดิม (YUYV):', old.width, old.height)       # 1280 720

    new = FakeCap()
    new.set(cv2.CAP_PROP_FOURCC, _fourcc('MJPG'))
    new.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    new.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
    print('ตั้ง MJPG ก่อน:', new.width, new.height)        # 1920 1080
```

### หมายเหตุการตรวจสอบโค้ดในภาคผนวก

ตรวจเมื่อ 2026-11-30 ด้วยสคริปต์ที่ดึงโค้ดจากเอกสารนี้ไปรันโดยตรง (ไม่ใช่สำเนาแยก) กับ `cv2` จำลองและ `default.json` จริง

| ภาคผนวก | ตรวจอะไร | ผล |
|---|---|---|
| A | MJPG ถูกตั้งตอน connect บน Linux, `connect` เรียกซ้ำได้ (เปิดกล้องครั้งเดียว), `apply_settings` ได้ 1920×1080, เฟรมทันทีหลังตั้งค่ายังเป็นขนาดเก่า แต่ `read(fresh=True)` ได้ขนาดใหม่, `set_prop` รายงาน ⚠ เมื่อค่าจริงไม่ตรง และข้ามเมื่อค่าเดิม, ปฏิเสธชื่อที่ไม่ขึ้นต้นด้วย `CAP_PROP_`, set/read ไม่ซ้อนกันเมื่อมี lock (ตัวตรวจจับถูกทดสอบแล้วว่าจับได้จริงเมื่อไม่มี lock), `disconnect` ไม่ทิ้ง thread | ผ่าน |
| B | `run_flow` กับ `default.json`: ลำดับ step ถูก (Trigger → 8, 10, 6 และ Start → 4, 3), Linux จำลองได้ ✓ ทั้งหมด, Windows จำลอง (YUYV) ได้ ⚠ ⚠ ✓ พร้อมค่าจริง `1280x720`, error หยุด flow ที่ node นั้น, route คืน `steps` และ 404 ถูกต้อง | ผ่าน |
| C | `get_profile_path('')` ไม่ throw, กันพาธ `../`, ชื่อ "กล้อง" ถูกตัดไม้โทจริง (ยืนยันข้อความใน F-09), บันทึก atomic ไม่มี `.tmp` ค้างและ `.bak` เป็นของเดิม | ผ่าน |
| D | `generate_frames` ย่อภาพได้และจบเมื่อกล้องถูกปิด | ผ่าน |
| E | JS ผ่าน `node --check` เท่านั้น ยังไม่ได้รันในเบราว์เซอร์ และยังไม่ได้ยืนยันค่าที่ `editor.fromJSON` คืนใน Rete 1.4.5 | ตรวจ syntax |
| F | ตรวจเฉพาะวงเล็บสมดุล ยังไม่ได้ดูผลกับ Rete จริง ต้องยืนยันชื่อ class ใน DevTools | ตรวจ syntax |
| G | `migrate_profile` ไม่แก้ข้อมูลเดิม, สายสมมาตรทั้งสองฝั่งหลังเปลี่ยนชื่อ socket, ลำดับรันก่อน/หลัง migrate เท่ากันทั้ง Start และ Trigger, executor เดิมยังรัน flow ที่ migrate แล้วได้, `get_execution_path_v2` ไม่วนไม่รู้จบเมื่อมีสายวนกลับ | ผ่าน |
| H | `FakeCap` ทำให้เห็นอาการแบบ Linux (ขอ 1080p ใน YUYV ได้ 1280×720) และ MJPG ก่อนแก้ได้ | ผ่าน |

**สิ่งที่ยังไม่ได้ทดสอบเลย:** กล้องจริงทั้ง Linux และ Windows, พฤติกรรมจริงของ OpenCV/V4L2 (เช่น ลำดับ W/H และเฟรมเก่า), Rete/Vue ในเบราว์เซอร์, และ custom node component ผลจากกล้องจำลองยืนยันได้แค่ว่าตรรกะของโค้ดทำงานตามที่ออกแบบ ไม่ได้ยืนยันว่า root cause บนเครื่องของคุณคือข้อ C-01 ให้ใช้ขั้นตอนในข้อ 4.3 เก็บข้อมูลจริงก่อนสรุป
