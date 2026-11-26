# t1archiver

Архиватор исполнений Torso T-1: официальный Project backup → отдельный MIDI-файл
на каждый паттерн, со своим темпом и каналами. Без ручного обхода банков.

## Что делает

1. Читает `project.zip` из T-1 Config (Project → Save).
2. Строит план: все непустые паттерны, их cycles, длины петель и BPM банков.
3. Считает, сколько тактов играть, чтобы каждый набор cycles проиграл `--sets` раз.
4. Сам гонит T-1 как follower: host-master clock, Program Change на границах,
   Start/Stop.
5. Пишет отдельный `BANKxx_PATTyy.mid` на каждый паттерн — Type 1,
   все `--sets` полных наборов циклов, свой темп и свои MIDI-каналы.
   Плюс `session.json`, `raw.jsonl`, `progress.json`; исходный `project.zip`
   копируется в папку сессии.
6. При сбое сессию можно пересобрать из raw-лога: `t1archiver convert <dir>`.

Запись идёт непрерывно; на паттерны она режется только при экспорте,
Torso между паттернами не перезапускается.

## Требования

- Windows 10/11, Python 3.10+.
- `mido` (только для SMF; realtime MIDI идёт через Windows `winmm`, без rtmidi).
- Torso T-1 по USB.
- Файл по умолчанию — `project.zip` в текущей папке; путь можно передать
  аргументом.
- T-1 Config нужен только чтобы сделать Project Save; во время записи его закрыть.
- Project Save также фиксирует `Settings.json`. Если менял MIDI-настройки после
  сохранения — сделай новый Project Save, иначе `doctor`/`run` увидят старые настройки.

```bash
python -m pip install -e .
```

## Настройки T-1 (host-master)

В T-1 Config → MIDI I/O:

```
USB In:  Notes On, Clock On, Start/stop On, Prg. Change On
USB Out: Notes On, Clock Off, Start/stop Off, Prg. Change On
Link:    off, Start/Stop Sync off
```

`autosave` можно оставить включённым; на запись это не влияет.

## Использование

```bash
# проверить порт, настройки и план, ничего не отправляя
t1archiver doctor project.zip --sets 12

# посмотреть план и оценку времени
t1archiver plan project.zip --sets 12

# записать полную сессию (~58 минут для текущего проекта)
t1archiver run project.zip --sets 12

# короткий тест: первые 2 паттерна, по одному набору cycles
t1archiver run project.zip --sets 1 --limit 2 --out test_run

# пересобрать MIDI, если сессия прервалась
t1archiver convert archives/2026-11-26_12sets
```

Если `project` не указан, берётся `project.zip` из текущей папки.
Порт ищется по подстроке `T-1`; можно задать `--port`.

## Что внутри сессии

Все файлы лежат в одной папке сессии, без подпапок.

- `BANKxx_PATTyy.mid` — **главный результат**: один паттерн, `--sets` полных
  наборов циклов (12 по умолчанию), свой темп, свои каналы. Внутри маркеры
  `set NN/12`, чтобы найти каждый прогон.
- `BANKxx_PATTyy.json` — bank, pattern, bpm, bars, sets, channels.
- `project.zip` — копия исходного Project backup для restore/трассировки.
  Для прослушивания не нужна.
- `session.json` — план, сегменты, BPM, cycles, длины, каналы, счётчики,
  список `pattern_files`.
- `raw.jsonl` — сырые MIDI-события; источник для `convert`.
- `progress.json` — записанные сегменты; обновляется после каждого паттерна.

## Как считается объём

Файлы банков в Project zip нумеруются с нуля: `0.t1` — это UI Bank 1,
`1.t1` — Bank 2, и так далее.

- `L` — длина петли трека в тактах: `steps × division / 384` (если `Length`
  конечный — берётся он).
- `C` — число cycles трека.
- Полный набор паттерна = `max` по трекам от `C × L`.
- `bars = sets × max(C × L)`.

Пример: 4 cycles × 1 такт = 4 такта/набор; 12 наборов = 48 тактов.
Если у трека петля 2 такта, 4 cycles × 2 = 8 тактов/набор; 12 наборов = 96 тактов.

## Ограничения

- Это запись исполнения, а не дамп параметров. Probability/voicing/harmony/random
  сохраняются как сыгранный результат, а не как настройки T-1.
- MIDI-канал ≠ трек T-1: несколько треков могут делить канал, один трек может
  идти в несколько каналов. Для восстановления routing берите его из дампа.
- CV/Gate-выходы в MIDI не попадают.
- Аудио-превью пока нет; MIDI сам по себе не звучит.
- Предполагается 4/4 и PC-смена на границе такта (проверено на 2.1.5).
- Если паттерн имеет нестандартный Quantize, смена может встать не на ту границу;
  это будет видно по маркерам/нотам.

## Безопасность

Инструмент не делает SysEx, не заливает прошивку, не вызывает restore/erase.
Только MIDI Clock, Start/Stop, Program Change и приём MIDI. Банки и настройки
T-1 не изменяются.

## Credits

Формат `.t1` — по обратной разработке
[pizboese/t1-backup-file-format](https://github.com/pizboese/t1-backup-file-format)
(MIT). См. `THIRD_PARTY_NOTICES.md`.
