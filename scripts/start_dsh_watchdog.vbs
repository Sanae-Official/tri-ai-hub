Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptDir)
venvPyw = repoRoot & "\.venv\Scripts\pythonw.exe"
venvPy = repoRoot & "\.venv\Scripts\python.exe"
targetPy = scriptDir & "\dsh_watchdog.py"

Set sh = CreateObject("WScript.Shell")
If fso.FileExists(venvPyw) Then
    sh.Run """" & venvPyw & """ """ & targetPy & """", 0, False
ElseIf fso.FileExists(venvPy) Then
    sh.Run """" & venvPy & """ """ & targetPy & """", 0, False
Else
    sh.Run "pythonw.exe """ & targetPy & """", 0, False
End If
