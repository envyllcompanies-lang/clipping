import numpy as np

from clipping.community import caption, media, source


def test_parse_posts_keeps_every_slide_at_original_size():
    th = lambda u: {"image": {"thumbnails": [{"url": u + "=s1080-c-fcrop64=1,0-rw-nd-v1", "width": 1080}]}}  # noqa: E731
    data = {
        "x": [
            {
                "backstagePostRenderer": {
                    "postId": "Ugk1",
                    "authorText": {"runs": [{"text": "Bandit"}]},
                    "contentText": {"runs": [{"text": "6 fighting moves in GTA 6"}]},
                    "voteCount": {"simpleText": "9.3K"},
                    "publishedTimeText": {"runs": [{"text": "2 hours ago"}]},
                    "backstageAttachment": {
                        "postMultiImageRenderer": {
                            "images": [
                                {"backstageImageRenderer": th("https://yt3.ggpht.com/a")},
                                {"backstageImageRenderer": th("https://yt3.ggpht.com/b")},
                            ]
                        }
                    },
                }
            }
        ]
    }
    (p,) = source.parse_posts(data, "BanditGorillaGaming")
    assert p.images == ["https://yt3.ggpht.com/a=s0", "https://yt3.ggpht.com/b=s0"]
    assert p.likes == 9300 and p.age_h == 2


def test_text_cards_dropped_game_pictures_kept():
    import cv2

    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:512, 0:512]
    game = np.dstack([(xx / 2 + rng.normal(0, 25, (512, 512))) % 255] * 3).astype(np.uint8)
    card = np.full((512, 512, 3), (90, 20, 60), np.uint8)
    cv2.putText(card, "WHICH ONE?", (40, 260), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 8)
    assert media.photo_share(card) < media.PHOTO_MIN < media.photo_share(game)
    assert media.CTA.search("WHICH GARAGE DID YOU GET FIRST?")


def test_caption_format_and_own_wording():
    src = "Every permanent stat boost in GTA 6, and exactly where it is 📍"
    out = caption.caption(src, "BanditGorillaGaming", 9)
    line, blank, credit = out.split("\n")
    assert blank == "" and credit == "BanditGorillaGaming (yt)"
    assert "exactly where it is" not in line and "stat boosts" in line


def test_short_caption_is_ours():
    from clipping.community.shorts import clip_line

    t = "This NPC did NOT expect that 😭 #gta6 #shorts"
    line = clip_line(t, "abc")
    assert "#" not in line and line != t and "npc" in line.lower()
    assert clip_line("#gta6 #shorts", "x") == "GTA 6 is wild for this 😭"
