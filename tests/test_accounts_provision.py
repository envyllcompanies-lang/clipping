

def test_first_page_used_when_channel_has_no_slot():
    from clipping.accounts.provision import _first_page

    pages = [{"id": "1", "access_token": "pt", "instagram_business_account": {"id": "9", "username": "x"}}]
    assert _first_page(pages, "facebook") == (True, {"id": "1", "page_token": "pt"})
    assert _first_page(pages, "instagram") == (True, {"id": "9", "page_token": "pt"})
    assert _first_page([{"id": "2"}], "instagram")[1] is None
