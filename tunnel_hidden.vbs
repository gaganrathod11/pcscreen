Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\PCRemote"
WshShell.Run """C:\PCRemote\.venv\Scripts\pythonw.exe"" ""C:\PCRemote\telegram_link.py""", 0, False