# Sector 30 analog conversion: hardware reference

Retrieved 2026-12-28.

## SpeedyBee TX ULTRA (TX1600), `speedybee-tx-ultra-1600/`

Sources: <https://www.speedybee.com/speedybee-tx-ultra/> (spec table, images, manual PDF).

| Parameter | Value |
|---|---|
| Model | SpeedyBee TX ULTRA |
| Frequency | 5.8 GHz, 48 channels (6 bands x 8) |
| Output power | PIT / 25 mW / 200 mW / 800 mW / Max (1.6 W) |
| Input voltage | 7-28 V (6S) |
| Working current | 90-560 mA at 12 V |
| 5 V output | 300 mA max |
| Video input impedance | 75 Ohm |
| Antenna connector | MMCX |
| Control protocol | IRC Tramp |
| Weight | 7 g without antenna |
| Size | 29 x 28 x 6 mm, 20 x 20 mm M2 holes |

Pads / JST: `7-28V`, `GND`, `5V OUT`, `GND`, `IRC`, `VIDEO`.

Button:

- short press: channel 1-8
- hold 2 s: band mode, short press cycles band 1-6
- hold 4 s: power mode, short press cycles 25 / 200 / 800 / Max
- hold 10 s: lock / unlock

LEDs (unlocked): blue solid = CH1, red solid = band 1. Orange: off = 25 mW, blink every 3 s = 200 mW,
every 2 s = 800 mW, every 1 s = 1000 mW, solid = Max, 4 blinks/s = PIT.
The LED table lists a 1000 mW step that the spec table and the button sequence do not.

Frequency table (MHz). In locked state some channels are disabled; the manual marks them in orange
(see the PDF, the text extraction does not carry the colour).

| Band | CH1 | CH2 | CH3 | CH4 | CH5 | CH6 | CH7 | CH8 |
|---|---|---|---|---|---|---|---|---|
| 1 A | 5865 | 5845 | 5825 | 5805 | 5785 | 5765 | 5745 | 5725 |
| 2 B | 5733 | 5752 | 5771 | 5790 | 5809 | 5828 | 5847 | 5866 |
| 3 E | 5705 | 5685 | 5665 | 5645 | 5885 | 5905 | 5925 | 5945 |
| 4 Airwave | 5740 | 5760 | 5780 | 5800 | 5820 | 5840 | 5860 | 5880 |
| 5 Race | 5658 | 5695 | 5732 | 5769 | 5806 | 5843 | 5880 | 5917 |
| 6 Low Race | 5362 | 5399 | 5436 | 5473 | 5510 | 5547 | 5584 | 5621 |

Betaflight: IRC Tramp on the UART wired to `IRC`, plus a VTX table. The manual names
`SpeedyBee-TX ULTRA (CE).json` and `SpeedyBee-TX ULTRA (USA).json`; neither file is linked on the
product page or the TX ULTRA download page, so they are not archived here.
A CLI VTX table for this unit is published in Oscar Liang's review
(<https://oscarliang.com/speedybee-tx1600-ultra-vtx/>) and is used in `../config-analog-2026.12.txt`.
The same review reports that the unit ships locked (25 mW only, some channels disabled) and that in
his test the 200 mW setting output the 800 mW level and the 800 mW setting output Max.

Observed on this quad (2026-12-28, 3S at 10.6 V): ships locked, IRC Tramp set commands are ignored until
unlocked (10 s button hold). A channel change trips a smoke stopper set to 1 A; 2 A holds.

Files:

- `SpeedyBee-TX-ULTRA-manual-EN.pdf`: official manual
- `wiring-diagram.png`: FC wiring section cropped from the manual
- `SB_TX-ULTRA-1..10.jpg`: product page graphics (9 = dimensions)
- `product-SB_TX1600-1..6`: product photos

## Caddx Baby Ratel 2, `caddx-baby-ratel-2/`

Source: user manual published by Rotorama (EU importer),
<https://www.rotorama.com/assets/docs/cceb27227ad5fca864de5ca2565e099a/46382-1/caddx-baby-ratel-2-manual-en.pdf>.
caddxfpv.com returned HTTP 429, so nothing here comes directly from Caddx.

| Parameter | Value |
|---|---|
| Sensor | 1/1.8" Starlight |
| Resolution | 1200 TVL |
| Lens / FOV | 1.8 mm / 165 deg |
| TV system | NTSC / PAL, switchable |
| Aspect ratio | 16:9 / 4:3, switchable |
| WDR / NR | Super WDR (HDR) / 3DNR |
| Min. illumination | 0.0001 lx |
| Shutter | PAL 1/50-1/100000 s, NTSC 1/60-1/100000 s |
| Video output | CVBS |
| Day / night | Auto / Color / B&W / EXT |
| Supply voltage | 4.5-26 V DC |
| Current | 160 mA at 5 V, 70 mA at 12 V |
| Operating temperature | -20 to +60 C |
| Size | 14 x 14 x 20.5 mm, 19 mm with bracket |
| Weight | 3 g |

Wiring, 3-pin connector: red = 4.5-26 V, black = GND, yellow = video out.
2-pin connector: green = OSD, black = GND, to the joystick board (setup only, not flown).

Camera menu: joystick press to enter. PAL/NTSC and 4:3/16:9 are under `VIDEO SETTING`
(`VIDEO STANDARD`, `IMAGE RATIO`). `SAVE EXIT` to store.

Files:

- `caddx-baby-ratel-2-manual-EN-rotorama.pdf`: importer manual (13 pages)
- `wiring-diagram.jpg`, `dimensions.jpg`, `mounting-14mm-19mm.jpg`, `product.jpg`: extracted from that PDF

## Wiring on the Cloud-149 FC

VTX on the top-right connector:

| FC pad | VTX pad |
|---|---|
| 9V | 7-28V |
| GND | GND |
| VTX | VIDEO |
| TX1 | IRC |

TX1 previously carried a serial blackbox logger (used for Gyroflow with Walksnail); it was removed.

Camera on the top-left connector (pads CAM, GND, 9V, 5V), three leftmost pins used:

| FC pad | Camera wire |
|---|---|
| CAM | yellow, video out |
| GND | black |
| 9V | red, 4.5-26 V |
