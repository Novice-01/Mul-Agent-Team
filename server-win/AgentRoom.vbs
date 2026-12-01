' Double-click to start Agent Room without a console window.
' Runs app.py with pythonw.exe. Add "--headless" to a shortcut target
' to run the server only (that is what install-autostart.bat does).
'
' Keep this file ASCII-only: WScript reads .vbs with the ANSI codepage.

Option Explicit

Dim fso, sh, here, py, args, extra, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = here

py = here & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(py) Then
    ' No venv yet: fall back to the system python so the user sees an error
    ' instead of nothing happening.
    py = "pythonw.exe"
End If

extra = ""
For i = 0 To WScript.Arguments.Count - 1
    extra = extra & " " & WScript.Arguments(i)
Next

args = """" & py & """ """ & here & "\app.py""" & extra

' 0 = hidden window, False = do not wait for exit
sh.Run args, 0, False
