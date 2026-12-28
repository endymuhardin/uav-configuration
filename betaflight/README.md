# Betaflight configurations

One folder per craft.

```
<craft>/
  BTFL_cli_<CRAFT>_<YYYYMMDD>_<HHMMSS>_<BOARD>-diff.txt   latest `diff all`
  BTFL_cli_<CRAFT>_<YYYYMMDD>_<HHMMSS>_<BOARD>-dump.txt   latest `dump all`
  config-*.txt     hand-written settings applied on factory defaults (scripts/bf.py apply)
  archives/        every older diff/dump, same naming
  firmware/        flashed .hex, its build options, factory-default dump
  hardware/        manuals, wiring, specifications
```

- `-backup.txt`: Betaflight Configurator's "backup" export (a diff without the command header).
- Files from before 2024 have no time of day; the field holds the firmware tag instead, e.g.
  `BTFL_cli_TURAES_20230704_bf442_HGLRCF722E-diff.txt`.
- `undated`: the capture date was never recorded.
- New backups are written in this format by `scripts/bf.py backup`. Move the previous pair to
  `archives/` when a new one is taken.

| Folder | Craft name | Board |
|---|---|---|
| `sector-30` | Papatong | MATEKF405CTR |
| `firefly-nano-v2` | FireflyNano2 | CRAZYBEEF4SX1280 |
| `flylens75` | FlyLens75 | CRAZYBEEF4SX1280 |
| `meteor75pro` | Meteor75Pro | CRAZYBEEF4SX1280 |
| `nazgul-hglrc-zeus` | Turaes | HGLRCF722E |
| `nazgul-speedybee-f405v4` | factory dump of the SpeedyBee F405 V4 | SPEEDYBEEF405V4 |

`common-settings.txt`: switch, VTX and OSD snippets shared across crafts. `osd-fonts/`: analog OSD fonts.
