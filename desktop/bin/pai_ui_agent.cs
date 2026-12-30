using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Diagnostics.CodeAnalysis;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;
using System.Windows.Forms;
using PaiWin32Helpers;

[assembly: SuppressMessage(
    "Naming",
    "CA1707:Identifiers should not contain underscores",
    Justification = "Preserves packaged Win32 helper executable name pai_ui_agent.exe.")]

namespace PaiDesktopControl
{
    internal static class Native
    {
        public const int INPUT_MOUSE = 0;
        public const int INPUT_KEYBOARD = 1;

        public const uint MOUSEEVENTF_MOVE = 0x0001;
        public const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
        public const uint MOUSEEVENTF_LEFTUP = 0x0004;
        public const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
        public const uint MOUSEEVENTF_RIGHTUP = 0x0010;
        public const uint MOUSEEVENTF_MIDDLEDOWN = 0x0020;
        public const uint MOUSEEVENTF_MIDDLEUP = 0x0040;
        public const uint MOUSEEVENTF_WHEEL = 0x0800;
        public const uint MOUSEEVENTF_VIRTUALDESK = 0x4000;
        public const uint MOUSEEVENTF_ABSOLUTE = 0x8000;

        public const uint KEYEVENTF_KEYUP = 0x0002;
        public const uint KEYEVENTF_UNICODE = 0x0004;

        public const int SM_XVIRTUALSCREEN = 76;
        public const int SM_YVIRTUALSCREEN = 77;
        public const int SM_CXVIRTUALSCREEN = 78;
        public const int SM_CYVIRTUALSCREEN = 79;

        public const int SW_RESTORE = 9;
        public const int SW_SHOW = 5;

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT
        {
            public int X;
            public int Y;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct MOUSEINPUT
        {
            public int dx;
            public int dy;
            public uint mouseData;
            public uint dwFlags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct KEYBDINPUT
        {
            public ushort wVk;
            public ushort wScan;
            public uint dwFlags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Explicit)]
        public struct INPUTUNION
        {
            [FieldOffset(0)]
            public MOUSEINPUT mi;
            [FieldOffset(0)]
            public KEYBDINPUT ki;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct INPUT
        {
            public int type;
            public INPUTUNION U;
        }

        public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool GetCursorPos(out POINT lpPoint);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool SetCursorPos(int X, int Y);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern int GetSystemMetrics(int nIndex);

        [DllImport("user32.dll", SetLastError = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern int GetWindowText(IntPtr hWnd, [Out] char[] lpString, int nMaxCount);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern int GetWindowTextLength(IntPtr hWnd);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, [MarshalAs(UnmanagedType.Bool)] bool fAttach);

        [DllImport("kernel32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        public static extern uint GetCurrentThreadId();
    }

    internal static class Program
    {
        private static readonly char[] PlusSeparator = { '+' };

        private static readonly Dictionary<string, ushort> KeyMap = new Dictionary<string, ushort>(StringComparer.OrdinalIgnoreCase)
        {
            {"enter", 0x0D}, {"return", 0x0D},
            {"tab", 0x09},
            {"esc", 0x1B}, {"escape", 0x1B},
            {"space", 0x20},
            {"backspace", 0x08}, {"back", 0x08},
            {"delete", 0x2E}, {"del", 0x2E},
            {"insert", 0x2D},
            {"home", 0x24}, {"end", 0x23},
            {"pageup", 0x21}, {"pgup", 0x21},
            {"pagedown", 0x22}, {"pgdn", 0x22},
            {"left", 0x25}, {"up", 0x26}, {"right", 0x27}, {"down", 0x28},
            {"ctrl", 0x11}, {"control", 0x11},
            {"alt", 0x12}, {"menu", 0x12},
            {"shift", 0x10},
            {"win", 0x5B}, {"lwin", 0x5B}, {"super", 0x5B},
            {"f1", 0x70}, {"f2", 0x71}, {"f3", 0x72}, {"f4", 0x73},
            {"f5", 0x74}, {"f6", 0x75}, {"f7", 0x76}, {"f8", 0x77},
            {"f9", 0x78}, {"f10", 0x79}, {"f11", 0x7A}, {"f12", 0x7B},
            {"a", 0x41}, {"b", 0x42}, {"c", 0x43}, {"d", 0x44}, {"e", 0x45},
            {"f", 0x46}, {"g", 0x47}, {"h", 0x48}, {"i", 0x49}, {"j", 0x4A},
            {"k", 0x4B}, {"l", 0x4C}, {"m", 0x4D}, {"n", 0x4E}, {"o", 0x4F},
            {"p", 0x50}, {"q", 0x51}, {"r", 0x52}, {"s", 0x53}, {"t", 0x54},
            {"u", 0x55}, {"v", 0x56}, {"w", 0x57}, {"x", 0x58}, {"y", 0x59}, {"z", 0x5A},
            {"0", 0x30}, {"1", 0x31}, {"2", 0x32}, {"3", 0x33}, {"4", 0x34},
            {"5", 0x35}, {"6", 0x36}, {"7", 0x37}, {"8", 0x38}, {"9", 0x39}
        };

        private static void TryEnableDpiAwareness()
        {
            try
            {
                _ = Native.SetProcessDPIAware();
            }
            catch (EntryPointNotFoundException ex)
            {
                Console.Error.WriteLine("Warning: SetProcessDPIAware entry point unavailable: " + ex.Message);
            }
            catch (DllNotFoundException ex)
            {
                Console.Error.WriteLine("Warning: user32.dll unavailable for DPI awareness: " + ex.Message);
            }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            TryEnableDpiAwareness();
            if (args == null || args.Length == 0)
            {
                PrintError("Missing command");
                return 1;
            }

            string cmd = args[0].ToLowerInvariant();
            bool checkFailsafe = true;
            for (int i = 0; i < args.Length; i++)
            {
                if (string.Equals(args[i], "--no-failsafe", StringComparison.Ordinal))
                {
                    checkFailsafe = false;
                }
            }

            try
            {
                if (cmd == "state")
                {
                    return CmdState(args);
                }
                if (cmd == "screenshot")
                {
                    return CmdScreenshot(args);
                }
                if (cmd == "focus_window")
                {
                    return CmdFocusWindow(args);
                }

                if (checkFailsafe && IsFailSafeTriggered())
                {
                    Console.WriteLine(PaiJson.FormatFailsafe());
                    return 2;
                }

                if (cmd == "mouse_move")
                {
                    return CmdMouseMove(args);
                }
                if (cmd == "mouse_click")
                {
                    return CmdMouseClick(args);
                }
                if (cmd == "mouse_drag")
                {
                    return CmdMouseDrag(args);
                }
                if (cmd == "mouse_scroll")
                {
                    return CmdMouseScroll(args);
                }
                if (cmd == "key_press")
                {
                    return CmdKeyPress(args);
                }
                if (cmd == "hotkey")
                {
                    return CmdHotkey(args);
                }
                if (cmd == "type_text")
                {
                    return CmdTypeText(args);
                }
                if (cmd == "uia_click")
                {
                    return CmdUiaClick(args);
                }
                if (cmd == "uia_set_text")
                {
                    return CmdUiaSetText(args);
                }

                PrintError("Unknown command: " + cmd);
                return 1;
            }
            catch (Win32Exception ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (COMException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (ElementNotAvailableException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (InvalidOperationException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (ArgumentException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (IOException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
            catch (UnauthorizedAccessException ex)
            {
                PrintError(ex.Message);
                return 1;
            }
        }

        private static bool IsFailSafeTriggered()
        {
            if (Native.GetCursorPos(out Native.POINT pt))
            {
                return PaiArgParser.IsFailsafePosition(pt.X, pt.Y);
            }
            return false;
        }

        private static void PrintError(string msg)
        {
            Console.WriteLine(PaiJson.FormatError(msg));
        }

        private static string GetProcessNameSafe(uint pid)
        {
            try
            {
                using (Process p = Process.GetProcessById((int)pid))
                {
                    return p.ProcessName;
                }
            }
            catch (ArgumentException)
            {
                // Process exited between window enumeration and lookup.
                return string.Empty;
            }
            catch (InvalidOperationException)
            {
                // Process exited before ProcessName was read.
                return string.Empty;
            }
            catch (Win32Exception)
            {
                // Elevated or protected process denied query access.
                return string.Empty;
            }
        }

        private static string GetWindowTitleSafe(IntPtr hWnd)
        {
            int len = Native.GetWindowTextLength(hWnd);
            if (len <= 0)
            {
                return string.Empty;
            }
            char[] buffer = new char[len + 1];
            int copied = Native.GetWindowText(hWnd, buffer, buffer.Length);
            return copied > 0 ? new string(buffer, 0, copied) : string.Empty;
        }

        private sealed class WindowInfo
        {
            public long Hwnd;
            public uint Pid;
            public string Process;
            public string Title;
            public int X;
            public int Y;
            public int W;
            public int H;
            public bool IsForeground;
        }

        private static List<WindowInfo> EnumerateVisibleWindows(IntPtr fgHwnd)
        {
            List<WindowInfo> list = new List<WindowInfo>();
            _ = Native.EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                if (!Native.IsWindowVisible(hWnd))
                {
                    return true;
                }
                string title = GetWindowTitleSafe(hWnd);
                if (string.IsNullOrWhiteSpace(title))
                {
                    return true;
                }
                if (!Native.GetWindowRect(hWnd, out Native.RECT r))
                {
                    return true;
                }
                int w = r.Right - r.Left;
                int h = r.Bottom - r.Top;
                if (w < 40 || h < 20)
                {
                    return true;
                }
                _ = Native.GetWindowThreadProcessId(hWnd, out uint pid);
                WindowInfo wi = new WindowInfo
                {
                    Hwnd = hWnd.ToInt64(),
                    Pid = pid,
                    Process = GetProcessNameSafe(pid),
                    Title = title,
                    X = r.Left,
                    Y = r.Top,
                    W = w,
                    H = h,
                    IsForeground = hWnd == fgHwnd
                };
                list.Add(wi);
                return list.Count < 35;
            }, IntPtr.Zero);
            return list;
        }

        private static int CmdState(string[] args)
        {
            int targetHwndInt = PaiArgParser.GetIntFlagOrDefault(args, "--hwnd", 0);
            int maxNodes = PaiArgParser.GetIntFlagOrDefault(args, "--max-nodes", 120);
            int maxDepth = PaiArgParser.GetIntFlagOrDefault(args, "--max-depth", 8);

            IntPtr fgHwnd = Native.GetForegroundWindow();
            IntPtr targetHwnd = targetHwndInt != 0 ? new IntPtr(targetHwndInt) : fgHwnd;

            int vLeft = Native.GetSystemMetrics(Native.SM_XVIRTUALSCREEN);
            int vTop = Native.GetSystemMetrics(Native.SM_YVIRTUALSCREEN);
            int vWidth = Native.GetSystemMetrics(Native.SM_CXVIRTUALSCREEN);
            int vHeight = Native.GetSystemMetrics(Native.SM_CYVIRTUALSCREEN);
            if (vWidth <= 0)
            {
                vWidth = Screen.PrimaryScreen.Bounds.Width;
            }
            if (vHeight <= 0)
            {
                vHeight = Screen.PrimaryScreen.Bounds.Height;
            }

            _ = Native.GetCursorPos(out Native.POINT cursor);

            List<WindowInfo> windows = EnumerateVisibleWindows(fgHwnd);

            uint fgPid = 0;
            if (fgHwnd != IntPtr.Zero)
            {
                _ = Native.GetWindowThreadProcessId(fgHwnd, out fgPid);
            }
            string fgTitle = fgHwnd != IntPtr.Zero ? GetWindowTitleSafe(fgHwnd) : string.Empty;
            string fgProc = fgPid != 0 ? GetProcessNameSafe(fgPid) : string.Empty;

            List<string> elemJsonList = new List<string>();
            if (targetHwnd != IntPtr.Zero)
            {
                try
                {
                    AutomationElement root = AutomationElement.FromHandle(targetHwnd);
                    if (root != null)
                    {
                        CollectUiaElements(root, 0, maxDepth, maxNodes, elemJsonList);
                    }
                }
                catch (ElementNotAvailableException ex)
                {
                    Console.Error.WriteLine("Warning: target window closed during UIA inspection: " + ex.Message);
                }
                catch (COMException ex)
                {
                    Console.Error.WriteLine("Warning: UIA COM failure inspecting target window: " + ex.Message);
                }
                catch (InvalidOperationException ex)
                {
                    Console.Error.WriteLine("Warning: UIA invalid state inspecting target window: " + ex.Message);
                }
                catch (ArgumentException ex)
                {
                    Console.Error.WriteLine("Warning: invalid HWND for UIA inspection: " + ex.Message);
                }
            }

            List<string> windowJsonList = new List<string>(windows.Count);
            for (int i = 0; i < windows.Count; i++)
            {
                WindowInfo wi = windows[i];
                string wiJson = new JsonObjectBuilder()
                    .AddLong("hwnd", wi.Hwnd)
                    .AddUInt("pid", wi.Pid)
                    .AddString("process", wi.Process)
                    .AddString("title", wi.Title)
                    .AddRawJson("rect", PaiJson.FormatIntArray(wi.X, wi.Y, wi.W, wi.H))
                    .AddBool("foreground", wi.IsForeground)
                    .Build();
                windowJsonList.Add(wiJson);
            }

            string screenJson = new JsonObjectBuilder()
                .AddInt("left", vLeft)
                .AddInt("top", vTop)
                .AddInt("width", vWidth)
                .AddInt("height", vHeight)
                .Build();

            string cursorJson = new JsonObjectBuilder()
                .AddInt("x", cursor.X)
                .AddInt("y", cursor.Y)
                .Build();

            string foregroundJson = new JsonObjectBuilder()
                .AddLong("hwnd", fgHwnd.ToInt64())
                .AddUInt("pid", fgPid)
                .AddString("process", fgProc)
                .AddString("title", fgTitle)
                .Build();

            string stateJson = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddRawJson("screen", screenJson)
                .AddRawJson("cursor", cursorJson)
                .AddRawJson("foreground", foregroundJson)
                .AddRawJson("windows", PaiJson.FormatRawArray(windowJsonList))
                .AddRawJson("elements", PaiJson.FormatRawArray(elemJsonList))
                .Build();

            Console.WriteLine(stateJson);
            return 0;
        }

        private static bool IsInteractiveControlType(ControlType ct)
        {
            return ct == ControlType.Button ||
                   ct == ControlType.Edit ||
                   ct == ControlType.Document ||
                   ct == ControlType.ComboBox ||
                   ct == ControlType.CheckBox ||
                   ct == ControlType.RadioButton ||
                   ct == ControlType.MenuItem ||
                   ct == ControlType.TabItem ||
                   ct == ControlType.ListItem ||
                   ct == ControlType.Hyperlink ||
                   ct == ControlType.TreeItem;
        }

        private static void CollectUiaElements(AutomationElement node, int depth, int maxDepth, int maxNodes, List<string> outJson)
        {
            if (node == null || depth > maxDepth || outJson.Count >= maxNodes)
            {
                return;
            }

            try
            {
                AutomationElement.AutomationElementInformation cur = node.Current;
                if (!cur.IsOffscreen && cur.IsEnabled)
                {
                    System.Windows.Rect rect = cur.BoundingRectangle;
                    if (!rect.IsEmpty && rect.Width >= 4 && rect.Height >= 4)
                    {
                        ControlType ct = cur.ControlType;
                        string name = (cur.Name ?? string.Empty).Trim();
                        string aid = (cur.AutomationId ?? string.Empty).Trim();
                        if ((IsInteractiveControlType(ct) || !string.IsNullOrEmpty(name))
                            && (IsInteractiveControlType(ct) || !string.IsNullOrEmpty(aid)))
                        {
                            int x = (int)Math.Round(rect.Left);
                            int y = (int)Math.Round(rect.Top);
                            int w = (int)Math.Round(rect.Width);
                            int h = (int)Math.Round(rect.Height);
                            int cx = x + (w / 2);
                            int cy = y + (h / 2);
                            string typeShort = ct != null
                                ? ct.ProgrammaticName.Replace("ControlType.", string.Empty)
                                : "Unknown";
                            if (name.Length > 120)
                            {
                                name = name.Substring(0, 120);
                            }
                            string entry = new JsonObjectBuilder()
                                .AddInt("id", outJson.Count)
                                .AddString("type", typeShort)
                                .AddString("name", name)
                                .AddString("aid", aid)
                                .AddInt("cx", cx)
                                .AddInt("cy", cy)
                                .AddRawJson("rect", PaiJson.FormatIntArray(x, y, w, h))
                                .Build();
                            outJson.Add(entry);
                        }
                    }
                }
            }
            catch (ElementNotAvailableException)
            {
                // Transient UIA node disappeared during traversal.
            }
            catch (COMException)
            {
                // Target provider rejected property query for this node.
            }
            catch (InvalidOperationException)
            {
                // Provider returned invalid property state for this node.
            }
            catch (NotSupportedException)
            {
                // Node does not support one of the queried UIA properties.
            }

            if (depth == maxDepth || outJson.Count >= maxNodes)
            {
                return;
            }

            try
            {
                TreeWalker walker = TreeWalker.ControlViewWalker;
                AutomationElement child = walker.GetFirstChild(node);
                int siblingGuard = 0;
                while (child != null && outJson.Count < maxNodes && siblingGuard < 80)
                {
                    CollectUiaElements(child, depth + 1, maxDepth, maxNodes, outJson);
                    child = walker.GetNextSibling(child);
                    siblingGuard++;
                }
            }
            catch (ElementNotAvailableException)
            {
                // Subtree detached while walking UIA children.
            }
            catch (COMException)
            {
                // UIA provider failed during TreeWalker traversal.
            }
            catch (InvalidOperationException)
            {
                // TreeWalker state invalidated by concurrent UI mutation.
            }
        }

        private static void MoveCursorAbsolute(int x, int y)
        {
            int vLeft = Native.GetSystemMetrics(Native.SM_XVIRTUALSCREEN);
            int vTop = Native.GetSystemMetrics(Native.SM_YVIRTUALSCREEN);
            int vWidth = Native.GetSystemMetrics(Native.SM_CXVIRTUALSCREEN);
            int vHeight = Native.GetSystemMetrics(Native.SM_CYVIRTUALSCREEN);
            if (vWidth <= 1)
            {
                vWidth = Screen.PrimaryScreen.Bounds.Width;
            }
            if (vHeight <= 1)
            {
                vHeight = Screen.PrimaryScreen.Bounds.Height;
            }

            int absX = PaiArgParser.ComputeAbsoluteScreenCoordinate(x, vLeft, vWidth);
            int absY = PaiArgParser.ComputeAbsoluteScreenCoordinate(y, vTop, vHeight);

            Native.INPUT[] inp = new Native.INPUT[1];
            inp[0].type = Native.INPUT_MOUSE;
            inp[0].U.mi.dx = absX;
            inp[0].U.mi.dy = absY;
            inp[0].U.mi.dwFlags = Native.MOUSEEVENTF_MOVE | Native.MOUSEEVENTF_ABSOLUTE | Native.MOUSEEVENTF_VIRTUALDESK;
            _ = Native.SendInput(1, inp, Marshal.SizeOf<Native.INPUT>());
            _ = Native.SetCursorPos(x, y);
        }

        private static int CmdMouseMove(string[] args)
        {
            if (!PaiArgParser.TryParseMouseMoveArgs(args, out int x, out int y, out string error))
            {
                PrintError(error);
                return 1;
            }
            MoveCursorAbsolute(x, y);
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "mouse_move")
                .AddInt("x", x)
                .AddInt("y", y)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdMouseClick(string[] args)
        {
            if (!PaiArgParser.TryParseMouseClickArgs(
                args,
                out int x,
                out int y,
                out string button,
                out int clicks,
                out string error))
            {
                PrintError(error);
                return 1;
            }

            uint downFlag = Native.MOUSEEVENTF_LEFTDOWN;
            uint upFlag = Native.MOUSEEVENTF_LEFTUP;
            if (button == "right")
            {
                downFlag = Native.MOUSEEVENTF_RIGHTDOWN;
                upFlag = Native.MOUSEEVENTF_RIGHTUP;
            }
            else if (button == "middle")
            {
                downFlag = Native.MOUSEEVENTF_MIDDLEDOWN;
                upFlag = Native.MOUSEEVENTF_MIDDLEUP;
            }

            MoveCursorAbsolute(x, y);
            Thread.Sleep(25);

            for (int c = 0; c < clicks; c++)
            {
                Native.INPUT[] inp = new Native.INPUT[2];
                inp[0].type = Native.INPUT_MOUSE;
                inp[0].U.mi.dwFlags = downFlag;
                inp[1].type = Native.INPUT_MOUSE;
                inp[1].U.mi.dwFlags = upFlag;
                _ = Native.SendInput(2, inp, Marshal.SizeOf<Native.INPUT>());
                if (c + 1 < clicks)
                {
                    Thread.Sleep(40);
                }
            }
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "mouse_click")
                .AddInt("x", x)
                .AddInt("y", y)
                .AddString("button", button)
                .AddInt("clicks", clicks)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdMouseDrag(string[] args)
        {
            if (!PaiArgParser.TryParseMouseDragArgs(
                args,
                out int x1,
                out int y1,
                out int x2,
                out int y2,
                out string error))
            {
                PrintError(error);
                return 1;
            }

            MoveCursorAbsolute(x1, y1);
            Thread.Sleep(30);
            Native.INPUT[] down = new Native.INPUT[1];
            down[0].type = Native.INPUT_MOUSE;
            down[0].U.mi.dwFlags = Native.MOUSEEVENTF_LEFTDOWN;
            _ = Native.SendInput(1, down, Marshal.SizeOf<Native.INPUT>());
            Thread.Sleep(40);

            const int steps = 10;
            for (int i = 1; i <= steps; i++)
            {
                int ix = x1 + ((x2 - x1) * i) / steps;
                int iy = y1 + ((y2 - y1) * i) / steps;
                MoveCursorAbsolute(ix, iy);
                Thread.Sleep(15);
            }

            Native.INPUT[] up = new Native.INPUT[1];
            up[0].type = Native.INPUT_MOUSE;
            up[0].U.mi.dwFlags = Native.MOUSEEVENTF_LEFTUP;
            _ = Native.SendInput(1, up, Marshal.SizeOf<Native.INPUT>());
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "mouse_drag")
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdMouseScroll(string[] args)
        {
            if (!PaiArgParser.TryParseMouseScrollArgs(
                args,
                out int x,
                out int y,
                out int delta,
                out string error))
            {
                PrintError(error);
                return 1;
            }

            MoveCursorAbsolute(x, y);
            Thread.Sleep(20);
            Native.INPUT[] inp = new Native.INPUT[1];
            inp[0].type = Native.INPUT_MOUSE;
            inp[0].U.mi.dwFlags = Native.MOUSEEVENTF_WHEEL;
            inp[0].U.mi.mouseData = unchecked((uint)(delta * 120));
            _ = Native.SendInput(1, inp, Marshal.SizeOf<Native.INPUT>());
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "mouse_scroll")
                .AddInt("delta", delta)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdKeyPress(string[] args)
        {
            if (args.Length < 2)
            {
                PrintError("Usage: key_press <key>");
                return 1;
            }
            string key = args[1].Trim();
            if (!KeyMap.TryGetValue(key, out ushort vk))
            {
                PrintError("Unsupported key: " + key);
                return 1;
            }
            Native.INPUT[] inp = new Native.INPUT[2];
            inp[0].type = Native.INPUT_KEYBOARD;
            inp[0].U.ki.wVk = vk;
            inp[1].type = Native.INPUT_KEYBOARD;
            inp[1].U.ki.wVk = vk;
            inp[1].U.ki.dwFlags = Native.KEYEVENTF_KEYUP;
            _ = Native.SendInput(2, inp, Marshal.SizeOf<Native.INPUT>());
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "key_press")
                .AddString("key", key)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdHotkey(string[] args)
        {
            if (args.Length < 2)
            {
                PrintError("Usage: hotkey <mod+key>");
                return 1;
            }
            string[] parts = args[1].Split(PlusSeparator, StringSplitOptions.RemoveEmptyEntries);
            List<ushort> vks = new List<ushort>();
            foreach (string p in parts)
            {
                if (!KeyMap.TryGetValue(p.Trim(), out ushort vk))
                {
                    PrintError("Unsupported hotkey token: " + p);
                    return 1;
                }
                vks.Add(vk);
            }
            if (vks.Count == 0)
            {
                PrintError("Empty hotkey");
                return 1;
            }

            List<Native.INPUT> seq = new List<Native.INPUT>();
            for (int i = 0; i < vks.Count; i++)
            {
                Native.INPUT d = new Native.INPUT();
                d.type = Native.INPUT_KEYBOARD;
                d.U.ki.wVk = vks[i];
                seq.Add(d);
            }
            for (int i = vks.Count - 1; i >= 0; i--)
            {
                Native.INPUT u = new Native.INPUT();
                u.type = Native.INPUT_KEYBOARD;
                u.U.ki.wVk = vks[i];
                u.U.ki.dwFlags = Native.KEYEVENTF_KEYUP;
                seq.Add(u);
            }
            Native.INPUT[] arr = seq.ToArray();
            _ = Native.SendInput((uint)arr.Length, arr, Marshal.SizeOf<Native.INPUT>());
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "hotkey")
                .AddString("keys", args[1])
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdTypeText(string[] args)
        {
            string b64 = PaiArgParser.GetFlagValue(args, "--b64", string.Empty);
            if (string.IsNullOrEmpty(b64))
            {
                PrintError("Usage: type_text --b64 <base64_utf8>");
                return 1;
            }
            if (!PaiArgParser.TryDecodeBase64Utf8(b64, out string text, out string decodeError))
            {
                PrintError(decodeError);
                return 1;
            }

            List<Native.INPUT> seq = new List<Native.INPUT>(text.Length * 2);
            for (int i = 0; i < text.Length; i++)
            {
                char ch = text[i];
                if (ch == '\r')
                {
                    continue;
                }
                if (ch == '\n')
                {
                    Native.INPUT d = new Native.INPUT();
                    d.type = Native.INPUT_KEYBOARD;
                    d.U.ki.wVk = 0x0D;
                    Native.INPUT u = new Native.INPUT();
                    u.type = Native.INPUT_KEYBOARD;
                    u.U.ki.wVk = 0x0D;
                    u.U.ki.dwFlags = Native.KEYEVENTF_KEYUP;
                    seq.Add(d);
                    seq.Add(u);
                }
                else
                {
                    Native.INPUT d = new Native.INPUT();
                    d.type = Native.INPUT_KEYBOARD;
                    d.U.ki.wScan = (ushort)ch;
                    d.U.ki.dwFlags = Native.KEYEVENTF_UNICODE;
                    Native.INPUT u = new Native.INPUT();
                    u.type = Native.INPUT_KEYBOARD;
                    u.U.ki.wScan = (ushort)ch;
                    u.U.ki.dwFlags = Native.KEYEVENTF_UNICODE | Native.KEYEVENTF_KEYUP;
                    seq.Add(d);
                    seq.Add(u);
                }
            }
            if (seq.Count > 0)
            {
                Native.INPUT[] arr = seq.ToArray();
                _ = Native.SendInput((uint)arr.Length, arr, Marshal.SizeOf<Native.INPUT>());
            }
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "type_text")
                .AddInt("chars", text.Length)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static int CmdFocusWindow(string[] args)
        {
            if (args.Length < 2)
            {
                PrintError("Usage: focus_window <title_or_process>");
                return 1;
            }
            string query = args[1].Trim();
            IntPtr fgHwnd = Native.GetForegroundWindow();
            List<WindowInfo> windows = EnumerateVisibleWindows(fgHwnd);
            WindowInfo match = null;
            foreach (WindowInfo wi in windows)
            {
                string title = wi.Title ?? string.Empty;
                string proc = wi.Process ?? string.Empty;
                if (title.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                    proc.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    match = wi;
                    break;
                }
            }
            if (match == null)
            {
                PrintError("No visible window matched: " + args[1]);
                return 1;
            }

            IntPtr target = new IntPtr(match.Hwnd);
            if (Native.IsIconic(target))
            {
                _ = Native.ShowWindow(target, Native.SW_RESTORE);
            }
            else
            {
                _ = Native.ShowWindow(target, Native.SW_SHOW);
            }
            uint fgThread = Native.GetWindowThreadProcessId(fgHwnd, out _);
            uint curThread = Native.GetCurrentThreadId();
            if (fgThread != 0 && fgThread != curThread)
            {
                _ = Native.AttachThreadInput(curThread, fgThread, true);
                _ = Native.SetForegroundWindow(target);
                _ = Native.AttachThreadInput(curThread, fgThread, false);
            }
            else
            {
                _ = Native.SetForegroundWindow(target);
            }
            string output = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "focus_window")
                .AddLong("hwnd", match.Hwnd)
                .AddString("title", match.Title)
                .Build();
            Console.WriteLine(output);
            return 0;
        }

        private static AutomationElement FindElementByQuery(IntPtr hwnd, string query)
        {
            AutomationElement root = AutomationElement.FromHandle(hwnd);
            if (root == null)
            {
                return null;
            }
            AutomationElement found = null;
            Queue<AutomationElement> queue = new Queue<AutomationElement>();
            queue.Enqueue(root);
            int visited = 0;
            TreeWalker walker = TreeWalker.ControlViewWalker;
            while (queue.Count > 0 && visited < 400)
            {
                AutomationElement cur = queue.Dequeue();
                visited++;
                try
                {
                    string name = (cur.Current.Name ?? string.Empty).Trim();
                    string aid = (cur.Current.AutomationId ?? string.Empty).Trim();
                    if ((!string.IsNullOrEmpty(name) && name.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0) ||
                        (!string.IsNullOrEmpty(aid) && string.Equals(aid, query, StringComparison.OrdinalIgnoreCase)))
                    {
                        found = cur;
                        break;
                    }
                    AutomationElement child = walker.GetFirstChild(cur);
                    int c = 0;
                    while (child != null && c < 80)
                    {
                        queue.Enqueue(child);
                        child = walker.GetNextSibling(child);
                        c++;
                    }
                }
                catch (ElementNotAvailableException)
                {
                    // Element became unavailable during BFS search; continue with remaining queue items.
                }
                catch (COMException)
                {
                    // Provider failed querying this element; continue searching siblings.
                }
                catch (InvalidOperationException)
                {
                    // Element state invalid during BFS search; continue searching.
                }
            }
            return found;
        }

        private static int CmdUiaClick(string[] args)
        {
            if (args.Length < 2)
            {
                PrintError("Usage: uia_click <name_or_aid> [--hwnd <int>]");
                return 1;
            }
            string query = args[1];
            int hwndInt = PaiArgParser.GetIntFlagOrDefault(args, "--hwnd", 0);
            IntPtr hwnd = hwndInt != 0 ? new IntPtr(hwndInt) : Native.GetForegroundWindow();
            AutomationElement el = FindElementByQuery(hwnd, query);
            if (el == null)
            {
                PrintError("UIA element not found: " + query);
                return 1;
            }

            if (el.TryGetCurrentPattern(InvokePattern.Pattern, out object patObj))
            {
                ((InvokePattern)patObj).Invoke();
                string output = new JsonObjectBuilder()
                    .AddBool("ok", true)
                    .AddString("action", "uia_click")
                    .AddString("method", "invoke")
                    .AddString("name", el.Current.Name ?? string.Empty)
                    .Build();
                Console.WriteLine(output);
                return 0;
            }
            System.Windows.Rect rect = el.Current.BoundingRectangle;
            if (!rect.IsEmpty)
            {
                int cx = (int)Math.Round(rect.Left + rect.Width / 2.0);
                int cy = (int)Math.Round(rect.Top + rect.Height / 2.0);
                return CmdMouseClick(new string[]
                {
                    "mouse_click",
                    cx.ToString(CultureInfo.InvariantCulture),
                    cy.ToString(CultureInfo.InvariantCulture)
                });
            }
            PrintError("UIA element has no InvokePattern or BoundingRectangle");
            return 1;
        }

        private static int CmdUiaSetText(string[] args)
        {
            if (args.Length < 2)
            {
                PrintError("Usage: uia_set_text <name_or_aid> --b64 <b64> [--hwnd <int>]");
                return 1;
            }
            string query = args[1];
            string b64 = PaiArgParser.GetFlagValue(args, "--b64", string.Empty);
            int hwndInt = PaiArgParser.GetIntFlagOrDefault(args, "--hwnd", 0);
            IntPtr hwnd = hwndInt != 0 ? new IntPtr(hwndInt) : Native.GetForegroundWindow();
            if (!PaiArgParser.TryDecodeBase64Utf8(b64, out string text, out string decodeError))
            {
                PrintError(decodeError);
                return 1;
            }
            AutomationElement el = FindElementByQuery(hwnd, query);
            if (el == null)
            {
                PrintError("UIA element not found: " + query);
                return 1;
            }

            if (el.TryGetCurrentPattern(ValuePattern.Pattern, out object patObj))
            {
                ((ValuePattern)patObj).SetValue(text);
                string output = new JsonObjectBuilder()
                    .AddBool("ok", true)
                    .AddString("action", "uia_set_text")
                    .AddString("method", "value_pattern")
                    .Build();
                Console.WriteLine(output);
                return 0;
            }
            try
            {
                el.SetFocus();
            }
            catch (ElementNotAvailableException ex)
            {
                Console.Error.WriteLine("Warning: unable to focus UIA element before typing: " + ex.Message);
            }
            catch (InvalidOperationException ex)
            {
                Console.Error.WriteLine("Warning: UIA element does not accept focus: " + ex.Message);
            }
            catch (COMException ex)
            {
                Console.Error.WriteLine("Warning: COM error focusing UIA element: " + ex.Message);
            }
            return CmdTypeText(new string[] { "type_text", "--b64", b64 });
        }

        private static int CmdScreenshot(string[] args)
        {
            string outPath = PaiArgParser.GetFlagValue(args, "--out", string.Empty);
            int maxWidth = PaiArgParser.GetIntFlagOrDefault(args, "--max-width", 1280);

            int vLeft = Native.GetSystemMetrics(Native.SM_XVIRTUALSCREEN);
            int vTop = Native.GetSystemMetrics(Native.SM_YVIRTUALSCREEN);
            int vWidth = Native.GetSystemMetrics(Native.SM_CXVIRTUALSCREEN);
            int vHeight = Native.GetSystemMetrics(Native.SM_CYVIRTUALSCREEN);
            if (vWidth <= 0)
            {
                vWidth = Screen.PrimaryScreen.Bounds.Width;
            }
            if (vHeight <= 0)
            {
                vHeight = Screen.PrimaryScreen.Bounds.Height;
            }

            using (Bitmap rawBmp = new Bitmap(vWidth, vHeight, PixelFormat.Format24bppRgb))
            {
                using (Graphics g = Graphics.FromImage(rawBmp))
                {
                    g.CopyFromScreen(vLeft, vTop, 0, 0, new Size(vWidth, vHeight), CopyPixelOperation.SourceCopy);
                }

                Bitmap finalBmp = rawBmp;
                Bitmap scaledBmp = null;
                try
                {
                    if (maxWidth > 0 && vWidth > maxWidth)
                    {
                        int newW = maxWidth;
                        int newH = (int)Math.Round(((double)vHeight * newW) / vWidth);
                        scaledBmp = new Bitmap(newW, newH);
                        using (Graphics sg = Graphics.FromImage(scaledBmp))
                        {
                            sg.InterpolationMode = InterpolationMode.HighQualityBicubic;
                            sg.DrawImage(rawBmp, 0, 0, newW, newH);
                        }
                        finalBmp = scaledBmp;
                    }

                    if (!string.IsNullOrEmpty(outPath))
                    {
                        string dir = Path.GetDirectoryName(outPath);
                        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                        {
                            _ = Directory.CreateDirectory(dir);
                        }
                        finalBmp.Save(outPath, ImageFormat.Png);
                        string output = new JsonObjectBuilder()
                            .AddBool("ok", true)
                            .AddInt("width", finalBmp.Width)
                            .AddInt("height", finalBmp.Height)
                            .AddInt("orig_width", vWidth)
                            .AddInt("orig_height", vHeight)
                            .AddString("path", outPath)
                            .Build();
                        Console.WriteLine(output);
                    }
                    else
                    {
                        using (MemoryStream ms = new MemoryStream())
                        {
                            finalBmp.Save(ms, ImageFormat.Png);
                            string b64 = Convert.ToBase64String(ms.ToArray());
                            string output = new JsonObjectBuilder()
                                .AddBool("ok", true)
                                .AddInt("width", finalBmp.Width)
                                .AddInt("height", finalBmp.Height)
                                .AddInt("orig_width", vWidth)
                                .AddInt("orig_height", vHeight)
                                .AddString("base64", b64)
                                .Build();
                            Console.WriteLine(output);
                        }
                    }
                }
                finally
                {
                    if (scaledBmp != null)
                    {
                        scaledBmp.Dispose();
                    }
                }
            }
            return 0;
        }
    }
}
