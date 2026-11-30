import requests
import json
import base64
import sys
import time
import re

# ================= main 中集中配置，按需修改 =================
# 你只需要改 main() 开头的这几个变量即可

URL_TEMPLATE = "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming"

# 文档中列出的常用标签，用于轻量校验
KNOWN_TAGS = {
    "happy", "excited", "bored", "sad", "distressed", "angry", "nervous",
    "fearful", "panicked", "surprised", "disgusted", "curious", "puzzled",
    "confident", "serious", "commanding", "pleading", "reassuring",
    "sarcastic", "laughing", "crying", "disappointed", "hopeless",
    "desperate", "frustrated", "worried", "embarrassed", "guilty",
    "thoughtful", "sympathetic", "indifferent",
    "very low pitch", "low pitch", "high pitch", "very high pitch",
    "very slow", "slow", "fast", "very fast",
    "very quiet", "quiet", "loud", "very loud",
    "hurried", "stammering", "whispering", "soft", "shouting",
    "muttering", "weak", "tired", "in pain", "panting", "trembling",
    "laughs", "chuckles", "giggles", "whimpers", "cries", "sobs", "wails",
    "screams", "scoffs", "inhales", "inhales deeply", "gasps", "exhales",
    "exhales sharply", "sighs", "pants", "wheezing", "clears throat",
    "coughs", "grunts", "groans", "sniffs", "sneezes", "smacks lips",
    "clicks tongue", "yawns", "laughing hysterically", "swallows",
}


def validate_tags(text: str) -> None:
    """轻量校验标签：检查中文括号、自造标签等常见问题。"""
    if re.search(r"【[^】]*】", text):
        print("[警告] 检测到中文方括号【】，标签只支持英文半角方括号 []。")
    tags = re.findall(r"\[([^\[\]]+)\]", text)
    unknown = [t for t in tags if t.strip().lower() not in KNOWN_TAGS]
    if unknown:
        print(f"[警告] 以下标签不在文档标准集合中，可能被过滤或当作普通文本读出：{unknown}")


def build_payload(text: str, model_id: str, enable_subtitle: bool = False) -> dict:
    return {
        "text": text,
        "model_id": model_id,
        "enable_subtitle": enable_subtitle,
        "output_format": {
            "format": "mp3",
            "sample_rate": 24000,
            "bit_rate": 64000,
        },
    }


def decode_audio_chunk(b64_chunk: str) -> bytes:
    """兼容可能存在的 data URI 前缀，如 data:audio/mp3;base64,..."""
    if "," in b64_chunk and b64_chunk.strip().lower().startswith("data:"):
        b64_chunk = b64_chunk.split(",", 1)[1]
    return base64.b64decode(b64_chunk)


def synthesize(api_key: str, voice_id: str, model_id: str, text: str,
               output_file: str, max_retries: int = 3, timeout: int = 60) -> bool:
    if not api_key or api_key == "你的_X-Api-Key_填在这里":
        print("错误：请先在 main() 中填入你的 API_KEY。")
        return False

    validate_tags(text)

    url = URL_TEMPLATE.format(voice_id=voice_id)
    headers = {"X-Api-Key": api_key, "Content-Type": "application/json"}
    payload = build_payload(text, model_id)

    for attempt in range(1, max_retries + 1):
        print(f"\n[尝试 {attempt}/{max_retries}] 请求语音合成，音色：{voice_id}")
        audio_data = bytearray()
        received_audio = False

        try:
            with requests.post(url, headers=headers, json=payload,
                               stream=True, timeout=timeout) as resp:
                if resp.status_code != 200:
                    print(f"请求失败，状态码：{resp.status_code}")
                    print(resp.text[:2000])
                    if 400 <= resp.status_code < 500:
                        return False
                    raise requests.exceptions.HTTPError(f"HTTP {resp.status_code}")

                for raw_line in resp.iter_lines(decode_unicode=False):
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue

                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        print(f"[跳过] 无法解析的行：{line[:80]}...")
                        continue

                    event_type = event.get("event")

                    if event_type == "ready":
                        print(f"会话就绪，Session ID: {event.get('session_id')}")

                    elif event_type == "audio":
                        b64_chunk = event.get("audio", "")
                        if not b64_chunk:
                            continue
                        try:
                            chunk_bytes = decode_audio_chunk(b64_chunk)
                            audio_data.extend(chunk_bytes)
                            received_audio = True
                            print(f"  收到音频块 {len(chunk_bytes)} 字节，累计 {len(audio_data)} 字节")
                        except Exception as e:
                            print(f"[错误] 音频块解码失败：{e}")

                    elif event_type == "final":
                        reason = event.get("reason")
                        print(f"合成结束，原因：{reason}")
                        if reason == "TTS_STREAM_FINAL_REASON_CLOSED":
                            break

                    elif event_type == "error":
                        print(f"[服务端错误] {json.dumps(event, ensure_ascii=False)}")
                        return False

                if audio_data:
                    with open(output_file, "wb") as f:
                        f.write(audio_data)
                    print(f"\n成功！音频已保存至：{output_file}，总大小：{len(audio_data)} 字节")
                    return True
                else:
                    print("\n未收到任何音频数据。")
                    if not received_audio and attempt < max_retries:
                        time.sleep(2)
                        continue
                    return False

        except requests.exceptions.RequestException as e:
            print(f"网络请求异常：{e}")
            if attempt < max_retries:
                time.sleep(2)
            else:
                return False
        except Exception as e:
            print(f"发生未知错误：{e}")
            return False

    return False


def main():
    ok = synthesize(API_KEY, VOICE_ID, MODEL_ID, TEXT, OUTPUT_FILE,
                    max_retries=3, timeout=60)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    # ==================== 只需要改这里 ====================
    API_KEY = "5aadc376-4432-4462-945a-76d3ea532e4e"  # 必填：default
    # API_KEY = "d7109a24-08ed-456c-8dc9-288367c8b0ca"  # 必填：JS61

    VOICE_ID = "S_GKcK2x2X1"  # 3.0 音色 ID
    MODEL_ID = "doubao-seed-tts-3.0"
    OUTPUT_FILE = "output1.mp3"  # 输出音频路径

    TEXT = (
        "[sad] 原以为这次没机会了。[happy] 刚收到通知，我们入选了！"
        # "[laughs] 这个主意太好了，我们今晚就试试。"
        # "[coughs] 不好意思，刚才笑得太急呛到了。"
    )
    # ====================================================
    main()
