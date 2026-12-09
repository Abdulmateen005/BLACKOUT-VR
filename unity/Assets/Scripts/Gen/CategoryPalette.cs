using UnityEngine;

namespace Blackout.Gen
{
    /// <summary>
    /// Greybox colours: one flat colour per building category and per ground type. They are
    /// written into the mesh as vertex colours, so the whole city uses a single material.
    /// </summary>
    public static class CategoryPalette
    {
        public static readonly Color32 Ground = new Color32(62, 64, 60, 255);
        public static readonly Color32 Road = new Color32(34, 35, 38, 255);
        public static readonly Color32 Footway = new Color32(92, 88, 80, 255);
        public static readonly Color32 Park = new Color32(48, 92, 50, 255);
        public static readonly Color32 Water = new Color32(38, 70, 110, 255);
        public static readonly Color32 Industrial = new Color32(86, 80, 72, 255);

        public static Color32 Building(string category)
        {
            switch (category)
            {
                case "hospital": return new Color32(205, 70, 70, 255);
                case "pharmacy": return new Color32(70, 185, 110, 255);
                case "police": return new Color32(60, 105, 205, 255);
                case "shop": return new Color32(225, 150, 60, 255);
                case "mall": return new Color32(155, 95, 195, 255);
                case "school": return new Color32(228, 208, 90, 255);
                case "mosque": return new Color32(60, 175, 175, 255);
                case "fuel": return new Color32(212, 85, 160, 255);
                case "apartment": return new Color32(150, 140, 130, 255);
                case "house": return new Color32(190, 172, 142, 255);
                case "industrial": return new Color32(112, 122, 138, 255);
                default: return new Color32(160, 160, 160, 255);
            }
        }

        public static Color32 Land(string kind)
        {
            switch (kind)
            {
                case "water": return Water;
                case "industrial": return Industrial;
                default: return Park;
            }
        }

        public static Color32 Scale(Color32 c, float factor)
        {
            return new Color32(Channel(c.r * factor), Channel(c.g * factor), Channel(c.b * factor), 255);
        }

        static byte Channel(float value)
        {
            return (byte)(value < 0f ? 0f : value > 255f ? 255f : value + 0.5f);
        }
    }
}
