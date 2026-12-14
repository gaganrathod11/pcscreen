Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
Set wmi = GetObject("winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2")

appDir = "C:\AppLog\System32Cache"
exePath = appDir & "\books.exe"
newExePath = appDir & "\books_new.exe"

Do
    Set procs = wmi.ExecQuery("Select ProcessId from Win32_Process where Name='books.exe'")
    If procs.Count = 0 Then
        If fso.FileExists(exePath) And Not fso.FileExists(newExePath) Then
            shell.CurrentDirectory = appDir
            shell.Run """" & exePath & """", 0, False
        End If
    End If
    WScript.Sleep 10000
Loop
