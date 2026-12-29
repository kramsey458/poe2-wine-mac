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

## Compare two builds or two settings

Input delay and smoothness count as much as the frame rate. This puts all three side by side, separately for standing, walking and heavy play:

```sh
python3 -IB labs/dxmt/motion.py ~/PoE2Session/Logs/Passes-new-….bin --before ~/PoE2Session/Logs/Passes-old-….bin
python3 -IB labs/dxmt/motion.py ~/PoE2Session/Logs/Passes-both-….bin --turns
```

**`--turns` is the better test.** It needs one launch with an option that switches off and on in blocks of 240 frames, such as `lead-abba`. Both sides then show the same scene. It does not fit `effect-tiles-abba`, `quad-reuse-abba` or `shader-abba`, which switch every 11 or 12 frames.

**Run `abba.py` on the same recording first.** If it says `count shifted by`, do not use `--turns`. It does not correct such a shift and could then report the opposite of the truth.

`--before` compares two launches. Record both with `--option pixels --option stalls` and play the same route. For one fight, name it on both sides: `--range "boss=21:05:00-21:06:25" --before-range "boss=20:41:10-20:42:30"`.

| Word | What stands behind it |
| --- | --- |
| **Speed** | Pictures a second |
| **Input delay** | The age of the picture, from the first GPU command of a frame until it is on screen, and the game's work before that command. Shorter is better. If the one shrinks and the other grows, the word is **MIXED**. |
| **Smoothness** | The change from one step to the next, the motion error and late starts. The motion error is the time between two pictures minus the time between the starts of their frames. |
| **Gaps** | Steps over 25, 33 and 50 ms, each minute |

- **Loads and brightness ramps are left out** of all rows. Two launches never have the same ones, and they used to fill the group "standing" with gaps. The first lines say how often they came and how many gaps they took along. Read those too, because a build that loads worse shows only there.
  - *A ramp:* macOS moves the brightness for two seconds, for example when a message comes or goes. It then draws the screen anew instead of showing the game's picture itself. `motion.py` looks for one to 4.5 seconds in which most pictures reach the screen over 6 ms after the GPU is done. A longer stretch has another cause, so it stays in. If macOS draws the screen anew all the time, as with a window, ramps cannot be told apart.
  - *A load:* a second in which the game read 100 MB or took 300 MB of memory, or in which a frame took over 100 ms with half as much. If the game holds itself back afterwards, up to five more seconds go with it. This needs `--option stalls` in both launches. A long frame without any of this is a freeze, and it stays in.
- **Heavy play is told by its effects:** at least 2 % of their pixels change in 0.1 s. A limit in GPU time would move the easier fights out of the group as soon as a build gets faster. Without `pixels` only the GPU time is left, and the report says so.
- **Why the age does not start at the present call:** a setting can let the game wait inside that call. Counted from there, the wait would hide its own gain. The time between the call's return and the first GPU command comes from the file of `stalls`, for frames after a call over 5 ms.
- **luck** is the share of random swaps between both sides that set them as far apart. A word needs 0.01 or less, shared by the rows behind it. When we compared recordings with themselves, 3 of 560 words claimed a change.
- **A low number of freezes is no proof that there were few.** The comparison works in blocks of 5 seconds and misses freezes that cross a border, most often long ones. `freezes.py` lists every gap.
- **No clear difference is not the same as no difference.** With `--turns`, one to two minutes of one kind of play showed a change of 5 ms in the age most of the time. 2 ms often stayed hidden.
- **CAREFUL** means that the amount of work differs by over a quarter. Then a part of every change can come from the scene. If nothing is said, the scenes can still differ. Two launches of the same build show how much.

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

If you give `--internet` a name, your DNS server sees that name. With a VPN, the first router can be the one of the VPN and not yours at home.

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
