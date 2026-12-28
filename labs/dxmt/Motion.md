# Tell slow frames, uneven starts, a waiting game and bad Wi-Fi apart

All of these feel like a stutter, but they have different causes. A higher frame rate cures only the first one.

| What happens | What it looks like | How to recognise it | Where to look next |
| --- | --- | --- | --- |
| **Slow frames** | The picture hangs for a moment | `motion.py`: **Speed** counts steps over 25 ms | [fight.py](Capture.md#find-what-makes-the-worst-fight-frames-slow) for the GPU, [the causes of gaps](Capture.md#name-the-cause-of-a-freeze) for everything else |
| **Uneven starts** | Things that move tremble, although the frame rate is high and steady | `motion.py`: **Starts   UNEVEN** | What the game or the renderer does every few frames. Often the frame before had to wait for a free picture (a drawable) when it was handed over |
| **Uneven pictures** | The same | `motion.py`: **Pictures UNEVEN** while the starts are even | The GPU, or the way to the display, such as another window above the game |
| **A waiting game** | Everything stops, effects too, while the frame counter stays high | `motion.py`: **World    STOOD STILL** | `network.py`. The game may have waited for its server |
| **Bad Wi-Fi** | Monsters jump, skills come late, or the world stops | `network.py`: **Router   UNSTEADY** | Your Wi-Fi. It matters only if `network.py` also says that something **LINES UP** with it |

## Record and read

```sh
python3 -IB labs/dxmt/session.py record fight --option pixels --option stalls --option network
python3 -IB labs/dxmt/motion.py ~/PoE2Session/Logs/Passes-fight-….bin
python3 -IB labs/dxmt/network.py ~/PoE2Session/Logs/Network-fight-….txt ~/PoE2Session/Logs/Passes-fight-….bin
```

Both print plain words first and numbers after them. `session.py report` runs `network.py` too.

`motion.py` describes all heavy play together, then everything else. Heavy means five seconds with a median GPU time of 13 ms or more, and `--heavy` changes that. Name your own stretches with `--range "boss=21:05:00-21:06:25"`. `--timeline` lists the launch in steps of five seconds.

## What motion.py measures

**Start** is the moment when the game makes the first GPU command buffer of a frame. The game reads its own clock before that, and no recording says when. If the game evens out its clock, uneven starts are less visible than the numbers say.

**A late start** comes at least 2.5 ms after its turn, and the next one or two frames win back at least half of that. What is usual comes from the six steps on either side. A step that nobody makes up for is not a late start, because the game simply got slower. When a slower stretch ends, its last frame can still be counted by mistake. The share for 1.5 and 4 ms is printed too. If the three tell different stories, do not build on one of them.

**Frame age** is the time from start to picture. **Game to shown** compares the time between two pictures with the time between their starts. If they differ, a moving object is shown at the wrong moment.

**The recorder** writes details of every seventh frame, and of every slow one. Slow frames often come just before a late start, so all detailed frames together make the recorder look guilty. `motion.py` compares only the frames that were kept by count, and warns if the recorder has a part in it.

**A beat** means that late starts come every so many frames. `motion.py` tries the same in milliseconds. If frames fit much better, something that counts frames is the cause, and not a clock or the network.

**The world stood still** if fewer than 0.05 % of the drawn pixels changed per 0.1 s, for at least 0.15 s. This needs `--option pixels`. A player who does nothing gives the same picture, so three more things must be true before it counts:

- The scene moved all the time in the three seconds before and after.
- Effects moved in it as they do in a fight, and they stopped too. They do that without the player.
- No menu, map or load came or went.

Even then, a paused game looks the same. If you paused, ignore that moment. The limits come from a few recordings of one player, so check them with a moment that you remember.

## What network.py measures

It asks the router about five times a second and counts the packets of this Mac twenty times a second. It uses the recorder's clock, and macOS stamps each answer when it arrives. The game does not make it wait, as it does with `ping`. It needs no special rights and under 1 % of one processor core.

**What leaves your Mac:** requests to your own router, and nothing else. `--internet HOST` also asks a computer of your choice, which then sees your address. It is off unless you name one. The log holds times and counts, but no address, no network name and not the name you gave.

| Line | How to read it |
| --- | --- |
| **Router** | The way between the Mac and the router. An answer is late from 15 ms over the usual time. Many routers answer such requests last, so a few late ones mean little. |
| **Internet** | If only this one is late, the trouble is behind the router. That computer is not the game's server. |
| **Packets** | 200 ms without a packet although at least 8 were due. A download in the background hides such moments. |
| **Beat** | Late answers in steps of a fixed time. |

**Lining up** is compared with chance. For each kind of trouble, `network.py` counts how often it came at most 300 ms before a moment of the game, or during it. Then it moves the network by 2 to 60 seconds, 999 times, and counts again. The report says how many hits chance gives. **Too few to tell** means that even a perfect match would prove nothing. That is usual for a single standstill, so read the list of what the network did at that moment.

If you change the Wi-Fi or plug in a cable while it runs, the log keeps asking the old router. Start a new recording then.

It cannot see everything. If only the game's own server stops, the router and the internet still answer in time. At most, the line **Packets** shows it.

### How strong a beat is

A list of late answers always has some beat that fits it best. So the test repeats the search with each late answer moved to another request within two seconds, 199 times. A beat counts if at most 1 in 100 of these lists has one as strong.

- We tried 120 invented logs without a beat, and none raised an alarm.
- A weak beat is missed. If late answers were three times as likely in one third of the beat, five minutes showed it in 8 of 22 invented logs. At four or five times as likely, it was 19 of 22.
- **Half and a third of a beat are not further findings.** 524 and 262 ms are one beat.
- 524 ms is a step in which Wi-Fi radios look for devices nearby, as for AirDrop. A match fits that cause and does not prove it. Record once with AirDrop and Handoff off, and once more with them on.
- A beat in the late answers says nothing about the game. Only **lining up** does.

## Check the tools

```sh
python3 -IB labs/dxmt/MotionCheck.py
python3 -IB labs/dxmt/NetworkCheck.py
```

They use invented recordings and logs. Requests go to this Mac itself.
