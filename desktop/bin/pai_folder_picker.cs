using System;
using System.Diagnostics.CodeAnalysis;
using System.IO;
using System.Runtime.InteropServices;
using PaiWin32Helpers;

[assembly: SuppressMessage(
    "Naming",
    "CA1707:Identifiers should not contain underscores",
    Justification = "Preserves packaged Win32 helper executable name pai_folder_picker.exe.")]

namespace Pai
{
    [ComImport]
    [Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    internal class FileOpenDialogRCW
    {
    }

    [ComImport]
    [Guid("d57c7288-d4ad-4768-be02-9d969532d960")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IFileOpenDialog
    {
        [PreserveSig]
        int Show(IntPtr parent);
        void SetFileTypes();
        void SetFileTypeIndex();
        void GetFileTypeIndex();
        void Advise();
        void Unadvise();
        void SetOptions(uint fos);
        void GetOptions(out uint fos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IntPtr ppsi);
        void GetCurrentSelection(out IntPtr ppsi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
        void AddPlace(IntPtr psi, int fdap);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string pszDefaultExtension);
        void Close(int hr);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr pFilter);
        void GetResults(out IntPtr ppenum);
        void GetSelectedItems(out IntPtr ppsai);
    }

    [ComImport]
    [Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IShellItem
    {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem ppsi);
        void GetDisplayName(uint sigdnName, [MarshalAs(UnmanagedType.LPWStr)] out string ppszName);
        void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        void Compare(IShellItem psi, uint hint, out int piOrder);
    }

    internal static class NativeMethods
    {
        [DllImport("user32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        internal static extern IntPtr GetForegroundWindow();

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        internal static extern int SHCreateItemFromParsingName(
            [MarshalAs(UnmanagedType.LPWStr)] string pszPath,
            IntPtr pbc,
            ref Guid riid,
            out IShellItem ppv);
    }

    internal static class Program
    {
        private const uint FosPickFolders = 0x20;
        private const uint FosForceFileSystem = 0x40;
        private const uint SigdnFileSysPath = 0x80058000;

        private static void TrySetInitialFolder(IFileOpenDialog dialog, string initialPath)
        {
            if (string.IsNullOrEmpty(initialPath) || !Directory.Exists(initialPath))
            {
                return;
            }

            try
            {
                Guid iid = new Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe");
                if (NativeMethods.SHCreateItemFromParsingName(initialPath, IntPtr.Zero, ref iid, out IShellItem folderItem) == 0
                    && folderItem != null)
                {
                    dialog.SetFolder(folderItem);
                    dialog.SetDefaultFolder(folderItem);
                }
            }
            catch (COMException ex)
            {
                Console.Error.WriteLine("Warning: unable to set initial folder via COM: " + ex.Message);
            }
            catch (ArgumentException ex)
            {
                Console.Error.WriteLine("Warning: invalid initial folder path: " + ex.Message);
            }
            catch (UnauthorizedAccessException ex)
            {
                Console.Error.WriteLine("Warning: access denied for initial folder: " + ex.Message);
            }
            catch (IOException ex)
            {
                Console.Error.WriteLine("Warning: I/O error setting initial folder: " + ex.Message);
            }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            FolderPickerOptions options = PaiArgParser.ParseFolderPickerArgs(args);

            try
            {
                IFileOpenDialog dialog = (IFileOpenDialog)new FileOpenDialogRCW();
                dialog.GetOptions(out uint dialogOptions);
                dialog.SetOptions(dialogOptions | FosPickFolders | FosForceFileSystem);

                if (!string.IsNullOrEmpty(options.Title))
                {
                    dialog.SetTitle(options.Title);
                }

                TrySetInitialFolder(dialog, options.InitialPath);

                IntPtr fg = NativeMethods.GetForegroundWindow();
                int hr = dialog.Show(fg);
                if (hr == 0)
                {
                    dialog.GetResult(out IShellItem item);
                    if (item != null)
                    {
                        item.GetDisplayName(SigdnFileSysPath, out string selectedPath);
                        if (!string.IsNullOrEmpty(selectedPath) && !string.IsNullOrEmpty(options.OutputPath))
                        {
                            File.WriteAllText(options.OutputPath, selectedPath);
                        }
                        return 0;
                    }
                }
                return 2; // Cancelled
            }
            catch (COMException ex)
            {
                WriteErrorFile(options.OutputPath, ex);
                return 1;
            }
            catch (IOException ex)
            {
                WriteErrorFile(options.OutputPath, ex);
                return 1;
            }
            catch (UnauthorizedAccessException ex)
            {
                WriteErrorFile(options.OutputPath, ex);
                return 1;
            }
            catch (InvalidOperationException ex)
            {
                WriteErrorFile(options.OutputPath, ex);
                return 1;
            }
        }

        private static void WriteErrorFile(string outPath, Exception ex)
        {
            if (!string.IsNullOrEmpty(outPath))
            {
                File.WriteAllText(outPath + ".err", ex.ToString());
            }
            Console.Error.WriteLine(PaiJson.FormatError(ex.Message));
        }
    }
}
