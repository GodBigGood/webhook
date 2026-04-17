Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")

dir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = dir

installCmd = "cmd /c python """ & dir & "\install_dependencies.py"""
installCode = WshShell.Run(installCmd, 1, True)

If installCode <> 0 Then
    MsgBox "Dependency installation failed. The showcase app was not started. Please check the console output.", vbCritical, "Squad Webhook Showcase"
    WScript.Quit installCode
End If

WshShell.Run "pythonw """ & dir & "\launcher.py""", 0, False
