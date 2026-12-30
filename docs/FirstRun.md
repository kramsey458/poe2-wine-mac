# The first real run

[Play PoE 2](../README.md#set-up-and-play) can now set up a Mac that has no copy of the game. **Nobody has done that for real yet.** This page is the list for the person who tries it first. Go through it from top to bottom, on a Mac that you can spare for a day, with at least 180 GB free. If something is different, note the step and the words on the screen, and [open an issue](https://github.com/kramsey458/poe2-wine-mac/issues). Leave out your user name and everything from inside the game.

**Tested so far:** the signature check and the unpacking, with the real installer. The setup with an installed game, on one Mac. **Tested only with stand-ins:** the questions of the first minute, the folder that moves itself, the app and everything around the download. **Never tried:** the game’s own program starting without a game.

## 1. The line for Terminal

- [ ] Best on a new account or a new Mac, without Apple’s Command Line Tools, Rosetta or Git.
- [ ] Since macOS 26.4, Terminal can stop a pasted line with **Possible malware, Paste blocked**. Note whether that happens, the exact words, and whether **Paste Anyway** is enough.
- [ ] The line from the README works as it is, and a second window opens by itself.
- [ ] macOS shows no warning about an unknown developer, and none about the file that opens.
- [ ] The folder `poe2-wine-mac` is in your home folder, and `poe2-wine-mac-main` is gone.
- [ ] Paste the line once with Wi-Fi off. It ends with an error, and nothing opens.

## 2. The first minute

- [ ] The terms open in the browser, in front of the window. It is clear that you have to come back to the window. **A** goes on, and any other key stops before anything was downloaded.
- [ ] The installer arrives without help. It is about 31 MB.
- [ ] If the page of the game opens instead, the link has changed. A click on **Windows** is enough, and the file is picked up from Downloads. Note whether macOS asks about that folder, and whether **Allow** is all it takes.
- [ ] Rosetta installs after **A** and **Return**. Press **Return** after the **A** for the terms as well. It must not answer Apple’s question.
- [ ] Apple’s window for the Command Line Tools opens in front. Note what it asks and whether it wants a password.
- [ ] With a second screen on a 14-inch MacBook Pro, the window asks to unplug it and goes on afterwards.
- [ ] After the window says that you can walk away, nothing asks for anything until the game opens. Note the time.

## 3. The setup

- [ ] All seven steps finish. Note how long that takes and which Mac it is.
- [ ] Step 5 says that the installer is signed by Grinding Gear Games.
- [ ] Close the window once in the middle and open **Play PoE 2** again. It goes on with the same step.

## 4. The game downloads itself

This is the part that nobody has seen. The game’s program starts with an empty `Content.ggpk`, under our own Wine.

- [ ] A window of the game opens and shows a download. Note whether the text is readable and the button works.
- [ ] The download makes progress. Note the speed, and compare it with the estimate from the first minute.
- [ ] The program may replace itself and start again. Note whether the Terminal window waits for the new one. It must not say that the game closed while the game is still open.
- [ ] Close the game in the middle. The Terminal window says that the download is not done. Open **Play PoE 2** again. The download goes on and does not start from zero.
- [ ] Do the same once by turning Wi-Fi off, and once by restarting the Mac.
- [ ] Try it once very early, before the download shows any progress. The next start must still work.
- [ ] Leave the Mac alone for an hour with the lid open. It does not sleep, and the download goes on. The screen may turn off.
- [ ] Note the size of `Content.ggpk` after the first few minutes. The setup takes the download for finished once that file has more than 100 GB and stops growing, so it must not have its full size from the start.
- [ ] Watch the free space. Note the lowest number and the final size of the game.

If the program stops with an error, the two files that help are `~/.poe2-dxmt-lab/logs/play.log` and `Logs/Game.log` in the folder of your profile. Look through them before you share anything.

## 5. Play

- [ ] The game reaches the sign-in screen, and signing in works.
- [ ] Your character enters an area.
- [ ] Close the game normally and start it once more. The file `~/.poe2-dxmt-lab/downloading` is gone after the first time that nothing was downloaded.
- [ ] The next start is quick and says nothing about a download.

## 6. The app and updates

- [ ] **Command** and **Space**, then **Play PoE 2** finds the app, also right after the setup.
- [ ] The app opens the game without a question or a warning from macOS.
- [ ] Rename the folder `poe2-wine-mac` and open the app. It says that the folder is gone and offers the project page. Rename it back.
- [ ] Paste the line from the README again. The new version starts with the same game and sign-in, and nothing downloads twice.
- [ ] The version from before is in `~/.poe2-dxmt-lab`, in a folder that starts with `old-project`.
- [ ] The next patch of the game works with **Play PoE 2** as well.

## What the checks don’t cover

- The signature check doesn’t ask whether the certificate was revoked. It uses what macOS already knows, without a network.
- An expired certificate is refused. The present one is valid until March 2029. If the makers of the game sign with another company name, the setup stops and needs an update.
- What the game’s program downloads is checked by that program, as on Windows. We don’t check it again.
