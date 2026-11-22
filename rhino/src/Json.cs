using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace DrawingIntelligence.RhinoLink
{
    // ----------------------------------------------------------------------
    // Minimal JSON: Rhino 7 and 8 share no JSON library a plug-in can rely on.
    // ----------------------------------------------------------------------
    internal static class Json
    {
        // --- 1) WRITING ---
        public static void Text(StringBuilder output, string value)
        {
            output.Append('"');
            foreach (char character in value ?? "")
            {
                switch (character)
                {
                    case '"': output.Append("\\\""); break;
                    case '\\': output.Append("\\\\"); break;
                    case '\n': output.Append("\\n"); break;
                    case '\r': output.Append("\\r"); break;
                    case '\t': output.Append("\\t"); break;
                    default:
                        if (character < ' ') output.Append("\\u").Append(((int)character).ToString("x4", CultureInfo.InvariantCulture));
                        else output.Append(character);
                        break;
                }
            }
            output.Append('"');
        }

        public static string Text(string value)
        {
            StringBuilder output = new StringBuilder();
            Text(output, value);
            return output.ToString();
        }

        public static string Number(double value)
        {
            return value.ToString("R", CultureInfo.InvariantCulture);
        }

        public static string TextList(IEnumerable<string> values)
        {
            StringBuilder output = new StringBuilder("[");
            foreach (string value in values)
            {
                if (output.Length > 1) output.Append(',');
                Text(output, value);
            }
            return output.Append(']').ToString();
        }

        // --- 2) READING ---
        // Objects become Dictionary<string, object>, arrays List<object>, numbers double.
        public static object Parse(string text)
        {
            int position = 0;
            object value = Value(text, ref position);
            Skip(text, ref position);
            if (position != text.Length) throw new FormatException("Unexpected text after JSON value.");
            return value;
        }

        public static Dictionary<string, object> Object(object value)
        {
            return value as Dictionary<string, object> ?? new Dictionary<string, object>();
        }

        public static object Get(Dictionary<string, object> source, string key)
        {
            object value;
            return source.TryGetValue(key, out value) ? value : null;
        }

        public static List<string> Texts(object value)
        {
            List<string> result = new List<string>();
            List<object> items = value as List<object>;
            if (items == null) return result;
            foreach (object item in items)
            {
                string entry = item as string;
                if (entry != null) result.Add(entry);
            }
            return result;
        }

        private static void Skip(string text, ref int position)
        {
            while (position < text.Length && char.IsWhiteSpace(text[position])) position++;
        }

        private static object Value(string text, ref int position)
        {
            Skip(text, ref position);
            if (position >= text.Length) throw new FormatException("Unexpected end of JSON.");
            char first = text[position];
            if (first == '{') return Members(text, ref position);
            if (first == '[') return Items(text, ref position);
            if (first == '"') return Quoted(text, ref position);
            if (Word(text, ref position, "true")) return true;
            if (Word(text, ref position, "false")) return false;
            if (Word(text, ref position, "null")) return null;
            int start = position;
            while (position < text.Length && "+-0123456789.eE".IndexOf(text[position]) >= 0) position++;
            if (position == start) throw new FormatException("Unexpected character in JSON.");
            return double.Parse(text.Substring(start, position - start), NumberStyles.Float, CultureInfo.InvariantCulture);
        }

        private static bool Word(string text, ref int position, string word)
        {
            if (string.CompareOrdinal(text, position, word, 0, word.Length) != 0) return false;
            position += word.Length;
            return true;
        }

        private static Dictionary<string, object> Members(string text, ref int position)
        {
            Dictionary<string, object> result = new Dictionary<string, object>();
            position++;
            Skip(text, ref position);
            if (position < text.Length && text[position] == '}')
            {
                position++;
                return result;
            }
            while (true)
            {
                Skip(text, ref position);
                if (position >= text.Length || text[position] != '"') throw new FormatException("Expected a JSON member name.");
                string name = Quoted(text, ref position);
                Skip(text, ref position);
                if (position >= text.Length || text[position] != ':') throw new FormatException("Expected ':' in JSON object.");
                position++;
                result[name] = Value(text, ref position);
                Skip(text, ref position);
                if (position >= text.Length) throw new FormatException("Unexpected end of JSON object.");
                char next = text[position++];
                if (next == '}') return result;
                if (next != ',') throw new FormatException("Expected ',' in JSON object.");
            }
        }

        private static List<object> Items(string text, ref int position)
        {
            List<object> result = new List<object>();
            position++;
            Skip(text, ref position);
            if (position < text.Length && text[position] == ']')
            {
                position++;
                return result;
            }
            while (true)
            {
                result.Add(Value(text, ref position));
                Skip(text, ref position);
                if (position >= text.Length) throw new FormatException("Unexpected end of JSON array.");
                char next = text[position++];
                if (next == ']') return result;
                if (next != ',') throw new FormatException("Expected ',' in JSON array.");
            }
        }

        private static string Quoted(string text, ref int position)
        {
            StringBuilder result = new StringBuilder();
            position++;
            while (position < text.Length)
            {
                char character = text[position++];
                if (character == '"') return result.ToString();
                if (character != '\\')
                {
                    result.Append(character);
                    continue;
                }
                if (position >= text.Length) break;
                char escape = text[position++];
                switch (escape)
                {
                    case 'n': result.Append('\n'); break;
                    case 'r': result.Append('\r'); break;
                    case 't': result.Append('\t'); break;
                    case 'b': result.Append('\b'); break;
                    case 'f': result.Append('\f'); break;
                    case 'u':
                        if (position + 4 > text.Length) throw new FormatException("Incomplete JSON escape.");
                        result.Append((char)int.Parse(text.Substring(position, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture));
                        position += 4;
                        break;
                    default: result.Append(escape); break;
                }
            }
            throw new FormatException("Unterminated JSON text.");
        }
    }
}
