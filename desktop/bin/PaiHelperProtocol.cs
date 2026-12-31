using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace PaiWin32Helpers
{
    public sealed class JsonObjectBuilder
    {
        private readonly StringBuilder _sb = new StringBuilder();
        private bool _hasFields;

        public JsonObjectBuilder()
        {
            _sb.Append('{');
        }

        private void AppendFieldPrefix(string key)
        {
            if (_hasFields)
            {
                _sb.Append(',');
            }
            _sb.Append('"');
            _sb.Append(PaiJson.Escape(key));
            _sb.Append("\":");
            _hasFields = true;
        }

        public JsonObjectBuilder AddString(string key, string value)
        {
            AppendFieldPrefix(key);
            _sb.Append('"');
            _sb.Append(PaiJson.Escape(value));
            _sb.Append('"');
            return this;
        }

        public JsonObjectBuilder AddInt(string key, int value)
        {
            AppendFieldPrefix(key);
            _sb.Append(value.ToString(CultureInfo.InvariantCulture));
            return this;
        }

        public JsonObjectBuilder AddLong(string key, long value)
        {
            AppendFieldPrefix(key);
            _sb.Append(value.ToString(CultureInfo.InvariantCulture));
            return this;
        }

        public JsonObjectBuilder AddUInt(string key, uint value)
        {
            AppendFieldPrefix(key);
            _sb.Append(value.ToString(CultureInfo.InvariantCulture));
            return this;
        }

        public JsonObjectBuilder AddBool(string key, bool value)
        {
            AppendFieldPrefix(key);
            _sb.Append(value ? "true" : "false");
            return this;
        }

        public JsonObjectBuilder AddRawJson(string key, string rawJson)
        {
            AppendFieldPrefix(key);
            _sb.Append(string.IsNullOrEmpty(rawJson) ? "null" : rawJson);
            return this;
        }

        public string Build()
        {
            return _sb.ToString() + "}";
        }
    }

    public static class PaiJson
    {
        public static string Escape(string value)
        {
            if (string.IsNullOrEmpty(value))
            {
                return string.Empty;
            }

            StringBuilder sb = new StringBuilder(value.Length + 8);
            for (int i = 0; i < value.Length; i++)
            {
                char c = value[i];
                switch (c)
                {
                    case '\\':
                        sb.Append("\\\\");
                        break;
                    case '"':
                        sb.Append("\\\"");
                        break;
                    case '\b':
                        sb.Append("\\b");
                        break;
                    case '\f':
                        sb.Append("\\f");
                        break;
                    case '\n':
                        sb.Append("\\n");
                        break;
                    case '\r':
                        sb.Append("\\r");
                        break;
                    case '\t':
                        sb.Append("\\t");
                        break;
                    default:
                        if (c < 32)
                        {
                            sb.AppendFormat(CultureInfo.InvariantCulture, "\\u{0:x4}", (int)c);
                        }
                        else
                        {
                            sb.Append(c);
                        }
                        break;
                }
            }
            return sb.ToString();
        }

        public static string FormatRawArray(IReadOnlyList<string> items)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append('[');
            if (items != null)
            {
                for (int i = 0; i < items.Count; i++)
                {
                    if (i > 0)
                    {
                        sb.Append(',');
                    }
                    sb.Append(items[i]);
                }
            }
            sb.Append(']');
            return sb.ToString();
        }

        public static string FormatIntArray(params int[] values)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append('[');
            if (values != null)
            {
                for (int i = 0; i < values.Length; i++)
                {
                    if (i > 0)
                    {
                        sb.Append(',');
                    }
                    sb.Append(values[i].ToString(CultureInfo.InvariantCulture));
                }
            }
            sb.Append(']');
            return sb.ToString();
        }

        public static string FormatError(string message)
        {
            return new JsonObjectBuilder()
                .AddBool("ok", false)
                .AddString("error", message ?? string.Empty)
                .Build();
        }

        public static string FormatFailsafe()
        {
            return new JsonObjectBuilder()
                .AddBool("ok", false)
                .AddBool("failsafe", true)
                .AddString("error", "Aborted by top-left corner (0,0) failsafe.")
                .Build();
        }
    }

    public sealed class FolderPickerOptions
    {
        public FolderPickerOptions(string title, string outputPath, string initialPath)
        {
            Title = title;
            OutputPath = outputPath;
            InitialPath = initialPath;
        }

        public string Title { get; }
        public string OutputPath { get; }
        public string InitialPath { get; }
    }

    public static class PaiArgParser
    {
        public const int MinCoordinate = -32768;
        public const int MaxCoordinate = 32767;
        public const int MinScrollDelta = -120;
        public const int MaxScrollDelta = 120;

        public static FolderPickerOptions ParseFolderPickerArgs(string[] args)
        {
            string[] safeArgs = args ?? Array.Empty<string>();
            string title = safeArgs.Length > 0 && !string.IsNullOrEmpty(safeArgs[0])
                ? safeArgs[0]
                : "Select Folder";
            string outPath = safeArgs.Length > 1 && safeArgs[1] != null ? safeArgs[1] : string.Empty;
            string initialPath = safeArgs.Length > 2 && safeArgs[2] != null ? safeArgs[2] : string.Empty;
            return new FolderPickerOptions(title, outPath, initialPath);
        }

        public static string GetFlagValue(string[] args, string flag, string defaultValue)
        {
            if (args == null || string.IsNullOrEmpty(flag))
            {
                return defaultValue;
            }
            for (int i = 0; i < args.Length - 1; i++)
            {
                if (string.Equals(args[i], flag, StringComparison.Ordinal))
                {
                    return args[i + 1] ?? defaultValue;
                }
            }
            return defaultValue;
        }

        public static int GetIntFlagOrDefault(string[] args, string flag, int defaultValue)
        {
            string val = GetFlagValue(args, flag, string.Empty);
            if (!string.IsNullOrEmpty(val)
                && int.TryParse(val, NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsed))
            {
                return parsed;
            }
            return defaultValue;
        }

        public static bool TryParseInt(string raw, string paramName, out int value, out string error)
        {
            if (string.IsNullOrWhiteSpace(raw)
                || !int.TryParse(raw.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out value))
            {
                value = 0;
                error = string.Format(
                    CultureInfo.InvariantCulture,
                    "Invalid integer for '{0}': '{1}'",
                    paramName,
                    raw ?? string.Empty);
                return false;
            }
            error = string.Empty;
            return true;
        }

        public static bool TryParseCoordinate(string raw, string paramName, out int value, out string error)
        {
            if (!TryParseInt(raw, paramName, out value, out error))
            {
                return false;
            }
            if (value < MinCoordinate || value > MaxCoordinate)
            {
                error = string.Format(
                    CultureInfo.InvariantCulture,
                    "Coordinate '{0}' out of bounds ({1}..{2}): {3}",
                    paramName,
                    MinCoordinate,
                    MaxCoordinate,
                    value);
                value = 0;
                return false;
            }
            return true;
        }

        public static bool TryParseMouseMoveArgs(string[] args, out int x, out int y, out string error)
        {
            x = 0;
            y = 0;
            if (args == null || args.Length < 3)
            {
                error = "Usage: mouse_move <x> <y>";
                return false;
            }
            if (!TryParseCoordinate(args[1], nameof(x), out x, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[2], nameof(y), out y, out error))
            {
                return false;
            }
            error = string.Empty;
            return true;
        }

        public static bool TryParseMouseClickArgs(
            string[] args,
            out int x,
            out int y,
            out string button,
            out int clicks,
            out string error)
        {
            x = 0;
            y = 0;
            button = "left";
            clicks = 1;
            if (args == null || args.Length < 3)
            {
                error = "Usage: mouse_click <x> <y>";
                return false;
            }
            if (!TryParseCoordinate(args[1], nameof(x), out x, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[2], nameof(y), out y, out error))
            {
                return false;
            }
            button = GetFlagValue(args, "--button", "left").Trim().ToLowerInvariant();
            if (button != "left" && button != "right" && button != "middle")
            {
                error = string.Format(
                    CultureInfo.InvariantCulture,
                    "Unsupported mouse button: '{0}'",
                    button);
                return false;
            }
            clicks = GetIntFlagOrDefault(args, "--clicks", 1);
            if (clicks < 1)
            {
                clicks = 1;
            }
            if (clicks > 3)
            {
                clicks = 3;
            }
            error = string.Empty;
            return true;
        }

        public static bool TryParseMouseDragArgs(
            string[] args,
            out int x1,
            out int y1,
            out int x2,
            out int y2,
            out string error)
        {
            x1 = 0;
            y1 = 0;
            x2 = 0;
            y2 = 0;
            if (args == null || args.Length < 5)
            {
                error = "Usage: mouse_drag <x1> <y1> <x2> <y2>";
                return false;
            }
            if (!TryParseCoordinate(args[1], nameof(x1), out x1, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[2], nameof(y1), out y1, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[3], nameof(x2), out x2, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[4], nameof(y2), out y2, out error))
            {
                return false;
            }
            error = string.Empty;
            return true;
        }

        public static bool TryParseMouseScrollArgs(
            string[] args,
            out int x,
            out int y,
            out int delta,
            out string error)
        {
            x = 0;
            y = 0;
            delta = 0;
            if (args == null || args.Length < 4)
            {
                error = "Usage: mouse_scroll <x> <y> <delta>";
                return false;
            }
            if (!TryParseCoordinate(args[1], nameof(x), out x, out error))
            {
                return false;
            }
            if (!TryParseCoordinate(args[2], nameof(y), out y, out error))
            {
                return false;
            }
            if (!TryParseInt(args[3], nameof(delta), out delta, out error))
            {
                return false;
            }
            if (delta < MinScrollDelta || delta > MaxScrollDelta)
            {
                error = string.Format(
                    CultureInfo.InvariantCulture,
                    "Scroll delta out of bounds ({0}..{1}): {2}",
                    MinScrollDelta,
                    MaxScrollDelta,
                    delta);
                delta = 0;
                return false;
            }
            error = string.Empty;
            return true;
        }

        public static bool IsFailsafePosition(int x, int y)
        {
            return x <= 2 && y <= 2;
        }

        public static int ComputeAbsoluteScreenCoordinate(int position, int virtualOrigin, int virtualSize)
        {
            int denominator = Math.Max(1, virtualSize - 1);
            double scaled = ((double)(position - virtualOrigin) * 65535.0) / denominator;
            if (scaled < 0.0)
            {
                return 0;
            }
            if (scaled > 65535.0)
            {
                return 65535;
            }
            return (int)Math.Round(scaled);
        }

        public static bool TryDecodeBase64Utf8(string b64, out string text, out string error)
        {
            if (string.IsNullOrEmpty(b64))
            {
                text = string.Empty;
                error = "Base64 payload cannot be empty.";
                return false;
            }
            try
            {
                byte[] bytes = Convert.FromBase64String(b64);
                text = Encoding.UTF8.GetString(bytes);
                error = string.Empty;
                return true;
            }
            catch (FormatException ex)
            {
                text = string.Empty;
                error = "Invalid base64 payload: " + ex.Message;
                return false;
            }
        }
    }
}
