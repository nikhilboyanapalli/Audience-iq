import random
from datetime import date, timedelta
from .db import db

BRANDS = [
    ("hyderabad-bites", "Hyderabad Bites", "Food & local discovery", "Hyderabad food explorers, students and young professionals", "Warm, curious, local, playful; never overly salesy"),
    ("techpulse-india", "TechPulse India", "Technology media", "Indian tech enthusiasts, builders and early adopters", "Sharp, useful, informed and approachable"),
    ("urbanwear", "UrbanWear", "Fashion & lifestyle", "Style-conscious urban shoppers aged 18–34", "Confident, expressive, inclusive and practical"),
]

def seed_if_empty():
    with db() as c:
        if c.execute("SELECT COUNT(*) FROM brands").fetchone()[0]:
            return
        c.executemany("INSERT INTO brands(id,name,category,audience,voice) VALUES(?,?,?,?,?)", BRANDS)
        rng = random.Random(41)
        today = date.today()
        patterns = {
          "hyderabad-bites": [
            ("Reel", "Budget-friendly eats", 1.34), ("Reel", "Behind the scenes", 1.42),
            ("Carousel", "Hidden local restaurants", 1.17), ("Static", "Promotional offer", .62),
            ("Carousel", "Food guides", 1.08), ("Reel", "Restaurant review", 1.25)],
          "techpulse-india": [
            ("Carousel", "Explainer / how-to", 1.38), ("Reel", "Product demo", 1.25),
            ("Static", "Breaking news", .91), ("Carousel", "Developer tips", 1.31),
            ("Reel", "Opinion / hot take", 1.12), ("Static", "Generic promotion", .55)],
          "urbanwear": [
            ("Reel", "Styling ideas", 1.35), ("Carousel", "How to style", 1.27),
            ("Reel", "Behind the scenes", 1.18), ("Static", "Product promotion", .72),
            ("Carousel", "Customer stories", 1.24), ("Reel", "Seasonal lookbook", 1.15)],
        }
        comments = {
          "hyderabad-bites": [("Please cover more affordable places near metro stations", "positive", "Affordability"), ("Love seeing small local restaurants get featured", "positive", "Local discovery"), ("Too many offer posts lately", "negative", "Promotions"), ("Can you do a late-night food guide?", "neutral", "Late-night food"), ("The kitchen clips feel so authentic", "positive", "Behind the scenes")],
          "techpulse-india": [("Can you explain this in simpler steps?", "neutral", "Explainers"), ("The hands-on demo was genuinely useful", "positive", "Product demos"), ("Less hype, more real benchmarks please", "negative", "Credibility"), ("Would love a beginner-friendly guide", "positive", "How-to"), ("The carousel was easy to save", "positive", "Carousels")],
          "urbanwear": [("Show outfits that work in Indian summer", "positive", "Practical styling"), ("Love seeing different body types represented", "positive", "Inclusivity"), ("More styling tips, fewer discount posts", "negative", "Promotions"), ("Can you show this in three budgets?", "positive", "Budget styling"), ("Behind-the-scenes shoots are fun", "positive", "Behind the scenes")]
        }
        for brand_id, rows in patterns.items():
            for i in range(72):
                fmt, topic, weight = rng.choice(rows)
                day = today - timedelta(days=rng.randint(0, 64))
                hour = rng.choice([9, 11, 13, 17, 18, 19, 20, 21])
                impressions = rng.randint(4500, 23000)
                # Give a few evening slots a mild uplift, but retain noise.
                timing = 1.08 if hour in [18, 19, 20] else 0.96
                base = impressions * rng.uniform(.055, .105) * weight * timing
                likes = int(base * rng.uniform(.55, .70))
                comm = int(base * rng.uniform(.04, .10))
                shares = int(base * rng.uniform(.08, .17))
                saves = max(0, int(base * rng.uniform(.10, .23)))
                pid = f"{brand_id[:2].upper()}-{i+1:03d}"
                caption = f"{topic}: a useful story for the {brand_id.replace('-', ' ')} community."
                c.execute("INSERT INTO posts(id,brand_id,posted_at,platform,format,topic,caption,impressions,likes,comments,shares,saves,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, brand_id, f"{day.isoformat()}T{hour:02d}:00:00", "Instagram", fmt, topic, caption, impressions, likes, comm, shares, saves, "synthetic"))
            for text, sentiment, topic in comments[brand_id]:
                for _ in range(7):
                    c.execute("INSERT INTO audience_comments(brand_id,comment,sentiment,topic,source) VALUES(?,?,?,?,?)", (brand_id, text, sentiment, topic, "synthetic"))
        c.execute(
            "INSERT INTO campaigns(brand_id,name,goal,start_date,end_date,notes,status) VALUES(?,?,?,?,?,?,?)",
            (
                "hyderabad-bites",
                "Evening Reels & Local Guides Sprint",
                "Increase saves and shares with behind-the-scenes Reels and budget guides",
                (today - timedelta(days=14)).isoformat(),
                (today - timedelta(days=7)).isoformat(),
                "Seeded 7-day campaign window ready for before/after autopsy comparison.",
                "planned",
            ),
        )
