/* "MeetDeck Server.exe": MeetDeck's own name for the Python that runs the server, so Windows Firewall and Task
   Manager show "MeetDeck" (with its icon) instead of "Python". It is pythonw.exe in all but name: it sits in the
   python folder next to python3XX.dll and hands its command line to Python (Py_Main), with no console window.
   Build (32-bit, like the embedded Python):
     i686-w64-mingw32-windres -DPYDLL=... server.rc -O coff -o server_res.o
     i686-w64-mingw32-gcc -O2 -s -mwindows -municode -DPYDLL=L\"python312.dll\" server.c server_res.o -lshell32 -o "MeetDeck Server.exe" */
#include <windows.h>
#include <shellapi.h>

#ifndef PYDLL
#error define PYDLL (the Python DLL name, a wide string)
#endif

typedef int (*py_main_t)(int, wchar_t **);

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, LPWSTR args, int show)
{
    wchar_t dll[MAX_PATH], *slash;
    HMODULE py;
    py_main_t py_main;
    wchar_t **argv;
    int argc;
    (void)h; (void)p; (void)args; (void)show;

    /* the Python DLL next to this .exe, by full path */
    if (!GetModuleFileNameW(NULL, dll, MAX_PATH)) return 1;
    slash = wcsrchr(dll, L'\\');
    if (!slash) return 1;
    slash[1] = 0;
    if (wcslen(dll) + wcslen(PYDLL) >= MAX_PATH) return 1;
    wcscat(dll, PYDLL);

    py = LoadLibraryExW(dll, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!py) {
        MessageBoxW(NULL, dll, L"MeetDeck couldn't load Python", MB_ICONERROR);
        return 1;
    }
    py_main = (py_main_t)GetProcAddress(py, "Py_Main");
    if (!py_main) {
        MessageBoxW(NULL, L"Py_Main not found", L"MeetDeck couldn't start Python", MB_ICONERROR);
        return 1;
    }
    argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return 1;
    return py_main(argc, argv);
}
