# Mosh Studio

Датамош для видео: открываешь ролик, выделяешь мышкой кусок на таймлайне, выбираешь режим на колесе, крутишь силу и жмёшь «МОШИТЬ».

![Медуза превращается в лаву, режим Kill I](docs/meduzy.webp)

![Окно программы](docs/okno.png)

## Режимы

| Режим | Что делает |
|---|---|
| Bloom | P-кадры повторяются, картинка течёт. Ролик становится длиннее |
| Kill I | убирает ключевые кадры: новая сцена ползёт по старой. Нужна склейка внутри выделенного куска |
| Shuffle | кадры движения меняются местами |
| Stutter | куски движения проигрываются по многу раз. Ролик становится длиннее |
| Glitch | битые байты внутри кадров |
| Звук/VST | кадры прогоняются как звук через эффекты и плагины |

Ease in и Ease out делают плавный вход и выход эффекта.

## Звук/VST

- Встроенные эффекты: Reverb, Delay, Chorus, Phaser, Distortion, Bitcrush, LadderFilter.
- «+ Плагин» добавляет свои VST2 и VST3, «Настроить» открывает окно плагина, 🎲 перемешивает его параметры.
- «как в старом Audacity (raw)» повторяет старый трюк с импортом видео как RAW: U-Law, A-Law или 8-bit, YUV или RGB.
- «→ WAV» сохраняет выделенный кусок видео как звук, чтобы обработать его в Audacity или DAW. «WAV →» собирает обратно. Имя файла не меняй, рядом должен лежать `.wav.json`.

Плагины ищутся в обычных папках VST. Если они лежат в другом месте, создай рядом с программой `plugins.txt` и напиши туда папки, по одной на строку.

![Kill I, Bloom и звук](docs/rezhimy.webp)

## Запуск на Windows

1. Поставь [Python](https://www.python.org/downloads/) и отметь «Add python.exe to PATH».
2. Скачай проект: Code → Download ZIP, распакуй.
3. Запусти `Mosh Studio.bat`. В первый раз он сам поставит ffmpeg и библиотеки, это займёт пару минут.

Готовое видео сохраняется рядом с исходником под новым именем, исходник не меняется.

## Если без батника

Нужны Python 3.9+ с tkinter, ffmpeg и ffprobe в PATH.

```
pip install -r requirements.txt
python mosh_studio.py
```

Видео на картинках: [медузы](https://commons.wikimedia.org/wiki/File:Chrysaora_fuscescens-Sea_nettle_(jellyfish).ogv), [ещё медуза](https://commons.wikimedia.org/wiki/File:Chrysaora_quinquecirrha-Sea_nettle_(jellyfish).ogv) и [лава](https://commons.wikimedia.org/wiki/File:Lava-explosion-kilauea.gif) с Wikimedia Commons, общественное достояние.
