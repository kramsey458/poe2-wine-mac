#Requires AutoHotkey v2.0
#NoTrayIcon
#SingleInstance Off
sample := Gui("-Caption +ToolWindow")
sample.AddText(, "Guide sample")
sample.Show("Hide w144 h48")
if !DllCall("IsWindow", "Ptr", sample.Hwnd)
    ExitApp(2)
sample.Destroy()
FileAppend("Window ready " A_AhkVersion, "*")
ExitApp(0)
