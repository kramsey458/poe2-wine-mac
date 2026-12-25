#Requires AutoHotkey v1.1.37+
#NoEnv
#NoTrayIcon
#SingleInstance Off
Gui, New, +Hwndsample -Caption +ToolWindow
Gui, Add, Text,, Guide sample
Gui, Show, Hide w144 h48
If !DllCall("IsWindow", "Ptr", sample)
    ExitApp, 2
Gui, Destroy
FileAppend, % "Window ready " A_AhkVersion, *
ExitApp, 0
