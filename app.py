import os, asyncio, edge_tts, requests, base64, glob, time, threading
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file

app = Flask(__name__)

AUDIO_DIR = os.path.join(os.path.dirname(__file__), 'static', 'audio')
os.makedirs(AUDIO_DIR, exist_ok=True)

# ✅ المفتاح من متغير البيئة فقط - لا تضعه هنا أبداً
API_KEY = os.environ.get("OPENROUTER_API_KEY", "")

# chat_history منفصل لكل جلسة - نستخدم lock لتجنب تعارض الطلبات المتزامنة
chat_history = []
history_lock = threading.Lock()

# ─── تنظيف ملفات الصوت القديمة ───────────────────────────────────────────────
def cleanup_audio():
    """احذف ملفات الصوت الأقدم من 5 دقائق"""
    try:
        now = time.time()
        for f in glob.glob(os.path.join(AUDIO_DIR, '*.mp3')):
            if now - os.path.getmtime(f) > 300:
                os.remove(f)
    except Exception:
        pass

# ─── Routes ───────────────────────────────────────────────────────────────────
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/get_audio')
def get_audio():
    fn = request.args.get('fn', '')
    # ✅ منع path traversal
    if '..' in fn or '/' in fn or '\\' in fn:
        return "forbidden", 403
    fpath = os.path.join(AUDIO_DIR, fn)
    if not os.path.exists(fpath):
        return "not found", 404
    return send_file(fpath, mimetype="audio/mpeg")

@app.route('/process', methods=['POST'])
def process():
    global chat_history

    # ✅ تحقق من وجود المفتاح
    if not API_KEY:
        return jsonify({'error': 'مفتاح API غير موجود. أضف OPENROUTER_API_KEY في متغيرات البيئة.'}), 500

    cleanup_audio()  # تنظيف الملفات القديمة في كل طلب

    try:
        mode       = request.form.get('mode', 'read')
        user_query = request.form.get('query', '').strip()
        img_file   = request.files.get('image')

        # ── ردود محلية سريعة بدون AI ──────────────────────────────────────
        if any(k in user_query for k in ["وقت", "ساعة", "تاريخ", "يوم"]):
            now = datetime.now()
            days_ar = ["الاثنين","الثلاثاء","الأربعاء","الخميس","الجمعة","السبت","الأحد"]
            day_name = days_ar[now.weekday()]
            res_text = now.strftime(f"اليوم {day_name}، الساعة %I:%M %p، بتاريخ %d-%m-%Y") \
                          .replace("AM","صباحاً").replace("PM","مساءً")

        else:
            # ── بناء محتوى الطلب ────────────────────────────────────────────
            content = []
            if user_query:
                content.append({"type": "text", "text": user_query})

            if img_file:
                img_bytes = img_file.read()
                img_b64   = base64.b64encode(img_bytes).decode()
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}
                })

            if not content:
                return jsonify({'error': 'لا توجد بيانات للمعالجة'}), 400

            # ── تعليمات النظام حسب الوضع ────────────────────────────────────
            if mode == 'read':
                sys_msg = (
                    "أنت محرك قراءة للمكفوفين. مهمتك الوحيدة: اقرأ كل النصوص الموجودة في الصورة "
                    "بالكامل مع تشكيل كامل. إذا لم يوجد نص اذكر ما تراه باختصار. "
                    "لا تضف تفسيراً أو تعليقاً. فقط النص المقروء."
                )
            elif mode == 'describe':
                sys_msg = (
                    "أنت مساعد للمكفوفين. اوصف ما أمامك بجملة واحدة واضحة ومفيدة بالعربية. "
                    "ركّز على: نوع الشيء، لونه، أي معلومة عملية مهمة. "
                    "مثال: 'أمامك علبة دواء باراسيتامول خمسمائة ملليغرام باللون الأبيض'. "
                    "جملة واحدة فقط، بدون تفاصيل زائدة."
                )
            else:  # chat
                sys_msg = (
                    "أنت مساعد ذكي للمكفوفين. أجب بوضوح وبلغة عربية سلسة مع تشكيل. "
                    "إجاباتك مختصرة ومباشرة. لا تستخدم علامات Markdown أو نجوم أو شرطات."
                )

            # ── إدارة تاريخ المحادثة ────────────────────────────────────────
            with history_lock:
                if not chat_history or mode in ('read', 'describe'):
                    # وضع القراءة والوصف: محادثة جديدة في كل مرة
                    current_history = [{"role": "system", "content": sys_msg}]
                else:
                    # وضع الدردشة: احتفظ بالسياق لكن حدّ 10 رسائل
                    if chat_history[0].get('role') != 'system':
                        chat_history.insert(0, {"role": "system", "content": sys_msg})
                    if len(chat_history) > 11:
                        chat_history = [chat_history[0]] + chat_history[-10:]
                    current_history = chat_history.copy()

                current_history.append({"role": "user", "content": content})

            # ── الاتصال بـ OpenRouter ────────────────────────────────────────
            resp = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "HTTP-Referer": "https://blindreader.app",
                    "X-Title": "BlindReader"
                },
                json={
                    "model": "google/gemini-2.0-flash-001",
                    "messages": current_history,
                    "temperature": 0.1 if mode in ('read', 'describe') else 0.4,
                    "max_tokens": 400 if mode in ('read', 'describe') else 600
                },
                timeout=50
            ).json()

            if 'error' in resp:
                return jsonify({'error': f"خطأ من الذكاء الاصطناعي: {resp['error'].get('message','')}"}), 500

            res_text = resp['choices'][0]['message']['content']

            # ✅ حفظ في التاريخ فقط في وضع الدردشة
            with history_lock:
                if mode == 'chat':
                    chat_history = current_history + [{"role": "assistant", "content": res_text}]

        # ── توليد الصوت ─────────────────────────────────────────────────────
        fname = f"{os.urandom(4).hex()}.mp3"
        fpath = os.path.join(AUDIO_DIR, fname)

        # ✅ اختر صوتاً حسب الوضع
        voice = "ar-EG-SalmaNeural"  # صوت نسائي واضح للقراءة والوصف
        if mode == 'chat':
            voice = "ar-SA-ZariyahNeural"  # صوت مختلف للدردشة لتمييزها

        asyncio.run(
            edge_tts.Communicate(res_text, voice).save(fpath)
        )

        return jsonify({
            'text': res_text,
            'audio_url': f'/get_audio?fn={fname}',
            'mode': mode
        })

    except requests.exceptions.Timeout:
        return jsonify({'error': 'انتهت مهلة الاتصال. تحقق من الإنترنت وحاول مجدداً.'}), 504
    except Exception as e:
        return jsonify({'error': f'خطأ: {str(e)}'}), 500


@app.route('/reset', methods=['POST'])
def reset():
    global chat_history
    with history_lock:
        chat_history = []
    return jsonify({'status': 'تم مسح المحادثة'})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
