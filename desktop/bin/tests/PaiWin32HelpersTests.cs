using System;
using System.Collections.Generic;
using System.Text;
using PaiWin32Helpers;
using Xunit;

namespace PaiWin32Helpers.Tests
{
    public sealed class PaiWin32HelpersTests
    {
        private static readonly string[] NegativeMoveArgs = { "mouse_move", "-1920", "540" };
        private static readonly string[] MissingMoveArgs = { "mouse_move", "100" };
        private static readonly string[] RightClickClampArgs = { "mouse_click", "250", "400", "--button", "RIGHT", "--clicks", "9" };
        private static readonly string[] LowClickArgs = { "mouse_click", "10", "20", "--clicks", "0" };
        private static readonly string[] BadButtonClickArgs = { "mouse_click", "10", "20", "--button", "xbutton" };
        private static readonly string[] ValidDragArgs = { "mouse_drag", "10", "20", "300", "400" };
        private static readonly string[] BadDragArgs = { "mouse_drag", "10", "20", "bad", "400" };
        private static readonly string[] CustomFolderPickerArgs = { "Pick Workspace", "C:\\temp\\out.txt", "C:\\Projects" };

        [Fact]
        public void MouseMoveParsesValidAndNegativeMultiMonitorCoordinates()
        {
            bool ok = PaiArgParser.TryParseMouseMoveArgs(
                NegativeMoveArgs,
                out int x,
                out int y,
                out string error);

            Assert.True(ok);
            Assert.Equal(-1920, x);
            Assert.Equal(540, y);
            Assert.Equal(string.Empty, error);
        }

        [Theory]
        [InlineData("-32768", "32767")]
        [InlineData("0", "0")]
        [InlineData("32767", "-32768")]
        public void MouseMoveAcceptsBoundaryCoordinates(string rawX, string rawY)
        {
            bool ok = PaiArgParser.TryParseMouseMoveArgs(
                new[] { "mouse_move", rawX, rawY },
                out _,
                out _,
                out string error);

            Assert.True(ok);
            Assert.Equal(string.Empty, error);
        }

        [Theory]
        [InlineData("abc", "100")]
        [InlineData("100", "not-an-int")]
        [InlineData("999999999999", "100")]
        [InlineData("-32769", "0")]
        [InlineData("0", "32768")]
        [InlineData("", "10")]
        public void MouseMoveRejectsInvalidOrOutOfBoundsCoordinates(string rawX, string rawY)
        {
            bool ok = PaiArgParser.TryParseMouseMoveArgs(
                new[] { "mouse_move", rawX, rawY },
                out _,
                out _,
                out string error);

            Assert.False(ok);
            Assert.False(string.IsNullOrWhiteSpace(error));
            string json = PaiJson.FormatError(error);
            Assert.StartsWith("{\"ok\":false,\"error\":\"", json, StringComparison.Ordinal);
            Assert.EndsWith("\"}", json, StringComparison.Ordinal);
        }

        [Fact]
        public void MouseMoveRejectsMissingArguments()
        {
            bool ok = PaiArgParser.TryParseMouseMoveArgs(
                MissingMoveArgs,
                out _,
                out _,
                out string error);

            Assert.False(ok);
            Assert.Equal("Usage: mouse_move <x> <y>", error);
        }

        [Fact]
        public void MouseClickValidatesButtonAndClampsClicks()
        {
            bool ok = PaiArgParser.TryParseMouseClickArgs(
                RightClickClampArgs,
                out int x,
                out int y,
                out string button,
                out int clicks,
                out string error);

            Assert.True(ok);
            Assert.Equal(250, x);
            Assert.Equal(400, y);
            Assert.Equal("right", button);
            Assert.Equal(3, clicks);
            Assert.Equal(string.Empty, error);
        }

        [Fact]
        public void MouseClickClampsLowClicksToOneAndRejectsUnknownButton()
        {
            bool okLow = PaiArgParser.TryParseMouseClickArgs(
                LowClickArgs,
                out _,
                out _,
                out string button,
                out int clicks,
                out _);

            Assert.True(okLow);
            Assert.Equal("left", button);
            Assert.Equal(1, clicks);

            bool okBadBtn = PaiArgParser.TryParseMouseClickArgs(
                BadButtonClickArgs,
                out _,
                out _,
                out _,
                out _,
                out string error);

            Assert.False(okBadBtn);
            Assert.Contains("Unsupported mouse button", error, StringComparison.Ordinal);
        }

        [Fact]
        public void MouseDragParsesValidAndRejectsInvalidCoordinates()
        {
            bool ok = PaiArgParser.TryParseMouseDragArgs(
                ValidDragArgs,
                out int x1,
                out int y1,
                out int x2,
                out int y2,
                out string error);

            Assert.True(ok);
            Assert.Equal(10, x1);
            Assert.Equal(20, y1);
            Assert.Equal(300, x2);
            Assert.Equal(400, y2);
            Assert.Equal(string.Empty, error);

            bool bad = PaiArgParser.TryParseMouseDragArgs(
                BadDragArgs,
                out _,
                out _,
                out _,
                out _,
                out string badError);

            Assert.False(bad);
            Assert.Contains("Invalid integer for 'x2'", badError, StringComparison.Ordinal);
        }

        [Theory]
        [InlineData("-120", true)]
        [InlineData("120", true)]
        [InlineData("0", true)]
        [InlineData("-121", false)]
        [InlineData("121", false)]
        [InlineData("scroll", false)]
        public void MouseScrollValidatesDeltaBounds(string rawDelta, bool expectedOk)
        {
            bool ok = PaiArgParser.TryParseMouseScrollArgs(
                new[] { "mouse_scroll", "100", "200", rawDelta },
                out _,
                out _,
                out _,
                out string error);

            Assert.Equal(expectedOk, ok);
            if (!expectedOk)
            {
                Assert.False(string.IsNullOrWhiteSpace(error));
            }
        }

        [Theory]
        [InlineData(0, 0, true)]
        [InlineData(2, 2, true)]
        [InlineData(-5, 1, true)]
        [InlineData(3, 2, false)]
        [InlineData(2, 3, false)]
        [InlineData(100, 100, false)]
        public void FailsafePositionChecksTopLeftThreshold(int x, int y, bool expected)
        {
            Assert.Equal(expected, PaiArgParser.IsFailsafePosition(x, y));
        }

        [Fact]
        public void ComputeAbsoluteScreenCoordinateHandlesEdgesAndMultiMonitorOrigin()
        {
            Assert.Equal(0, PaiArgParser.ComputeAbsoluteScreenCoordinate(0, 0, 1920));
            Assert.Equal(65535, PaiArgParser.ComputeAbsoluteScreenCoordinate(1919, 0, 1920));
            Assert.Equal(0, PaiArgParser.ComputeAbsoluteScreenCoordinate(-1920, -1920, 3840));
            Assert.Equal(0, PaiArgParser.ComputeAbsoluteScreenCoordinate(-5000, 0, 1920));
            Assert.Equal(65535, PaiArgParser.ComputeAbsoluteScreenCoordinate(5000, 0, 1920));
            Assert.Equal(0, PaiArgParser.ComputeAbsoluteScreenCoordinate(0, 0, 1));
        }

        [Fact]
        public void TryDecodeBase64Utf8HandlesValidAndMalformedPayloads()
        {
            string b64 = Convert.ToBase64String(Encoding.UTF8.GetBytes("Hello \"HUGUR\"\nLine2"));
            bool ok = PaiArgParser.TryDecodeBase64Utf8(b64, out string text, out string error);

            Assert.True(ok);
            Assert.Equal("Hello \"HUGUR\"\nLine2", text);
            Assert.Equal(string.Empty, error);

            bool bad = PaiArgParser.TryDecodeBase64Utf8("%%%not-base64%%%", out _, out string badError);
            Assert.False(bad);
            Assert.Contains("Invalid base64 payload", badError, StringComparison.Ordinal);
        }

        [Fact]
        public void ParseFolderPickerArgsAppliesDefaultsAndPreservesValues()
        {
            FolderPickerOptions defaults = PaiArgParser.ParseFolderPickerArgs(Array.Empty<string>());
            Assert.Equal("Select Folder", defaults.Title);
            Assert.Equal(string.Empty, defaults.OutputPath);
            Assert.Equal(string.Empty, defaults.InitialPath);

            FolderPickerOptions custom = PaiArgParser.ParseFolderPickerArgs(CustomFolderPickerArgs);
            Assert.Equal("Pick Workspace", custom.Title);
            Assert.Equal("C:\\temp\\out.txt", custom.OutputPath);
            Assert.Equal("C:\\Projects", custom.InitialPath);
        }

        [Fact]
        public void JsonEscapeEscapesQuotesBackslashesAndControlChars()
        {
            string input = "a\"b\\c\bd\fe\nf\rg\th\u0000\u001f";
            string escaped = PaiJson.Escape(input);

            Assert.Equal("a\\\"b\\\\c\\bd\\fe\\nf\\rg\\th\\u0000\\u001f", escaped);
            Assert.Equal(string.Empty, PaiJson.Escape(null));
            Assert.Equal(string.Empty, PaiJson.Escape(string.Empty));
        }

        [Fact]
        public void JsonObjectBuilderFormatsStructuredResponses()
        {
            string errJson = PaiJson.FormatError("Bad \"arg\"\nline2");
            Assert.Equal("{\"ok\":false,\"error\":\"Bad \\\"arg\\\"\\nline2\"}", errJson);

            string failsafeJson = PaiJson.FormatFailsafe();
            Assert.Equal(
                "{\"ok\":false,\"failsafe\":true,\"error\":\"Aborted by top-left corner (0,0) failsafe.\"}",
                failsafeJson);

            string nested = new JsonObjectBuilder()
                .AddBool("ok", true)
                .AddString("action", "mouse_click")
                .AddInt("x", -10)
                .AddInt("y", 20)
                .AddRawJson("rect", PaiJson.FormatIntArray(1, 2, 3, 4))
                .AddRawJson("items", PaiJson.FormatRawArray(new List<string> { "{\"id\":0}", "{\"id\":1}" }))
                .Build();

            Assert.Equal(
                "{\"ok\":true,\"action\":\"mouse_click\",\"x\":-10,\"y\":20,\"rect\":[1,2,3,4],\"items\":[{\"id\":0},{\"id\":1}]}",
                nested);
        }
    }
}
