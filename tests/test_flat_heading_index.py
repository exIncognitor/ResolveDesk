from resolvedesk.retrieval import markdown_chunks


def test_duplicate_flat_subheadings_inherit_the_correct_product():
    text = ("## 4 Devices\n## 4.1 Tablet\n## Recovery\nKeep tablet connected.\n"
            "## 4.2 Printer\n## Recovery\nWait for indicator.\n## Unrelated\nOther.\n")
    chunks = markdown_chunks(text)
    recovery = [chunk for chunk in chunks if chunk["content"].startswith("## Recovery")]
    assert [chunk["section"] for chunk in recovery] == ["4.1 Tablet / Recovery", "4.2 Printer / Recovery"]
    assert chunks[-1]["section"] == "Unrelated"
    assert all(chunk["content"] == text[chunk["start"]:chunk["end"]] for chunk in chunks)


def test_properly_nested_markdown_keeps_its_existing_path():
    text = "# 5 Devices\n## 5.1 Router\n### Recovery\nOpen console.\n"
    assert markdown_chunks(text)[-1]["section"] == "5 Devices / 5.1 Router / Recovery"
