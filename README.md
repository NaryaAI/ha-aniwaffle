# Aniwaffle for Home Assistant

Text-to-speech with the anime-style voices of [Aniwaffle](https://aniwaffle.com). Use it for announcements in automations and for the replies of your voice assistant.

It speaks English, Japanese, Korean and Chinese. Every voice speaks all four, and follows the language of the text.

You need Home Assistant 2026.10.4 or later and an [Aniwaffle API key](https://aniwaffle.com/app/keys).

## Install

1. In Home Assistant, open **Settings** › **Marketplace**. On versions before 2026.11, open **HACS**.
2. Search for `Aniwaffle`, open it and select **Install** (**Download** in HACS).
3. Restart Home Assistant if it asks you to.

If the search does not find it, add `https://github.com/NaryaAI/ha-aniwaffle` as a custom repository of the type **Integration** first. To install by hand, copy `custom_components/aniwaffle` into the `custom_components` folder of your configuration and restart.

## Set up

1. Open **Settings** › **Devices & services** › **Add integration** and choose **Aniwaffle**.
2. Paste your API key.
3. Choose a voice and a model.

To change the voice or the model later, select the gear on the page of the integration. The list has the built-in voices and the voices of your own workspace. To change the key, select **Reconfigure** in the menu next to the gear.

## Use

**Try it:** open **Media** › **Text-to-speech** › **Aniwaffle**, enter a message and select **Say**.

**In an automation:**

```yaml
action: tts.speak
target:
  entity_id: tts.aniwaffle
data:
  media_player_entity_id: media_player.living_room
  message: The bath is ready.
```

To use another voice or model for one message, add its name or ID:

```yaml
  options:
    voice: Miharu
    model: Waffle Mono 0.1 Preview
```

**In a voice assistant:** open **Settings** › **Voice assistants**, select your assistant and choose **Aniwaffle** under **Text-to-speech**. The assistant keeps the voice you choose there, also when you change the voice of the integration later.

**Emotions and sounds:** write tags into the message, for example `<happy>Welcome home!</happy>` or `[laughing]`. See [emotion and sound tags](https://aniwaffle.com/docs/emotion-tags).

## Good to know

- The message is sent to `aniwaffle.com` to be spoken, together with the name and version of this integration. No other data of your home is sent, and no other host is used.
- Every new message uses credits of your API key. Home Assistant keeps finished announcements and plays them again without a new request.
- Long messages are sent in parts of at most 500 characters, cut at the end of a sentence.
- New voices of your workspace appear after you select **Reload** in the menu of the integration.
- Check the license of a voice before you publish or sell audio made with it.

## When it does not speak

Look in **Settings** first. A refused key, missing credits or a deleted voice show up there with the reason. For everything else, the reason is in **Settings** › **System** › **Logs**, in the line that starts with "Error getting audio".

| Reason | What to do |
| --- | --- |
| "is never closed" or "is not a Waffle tag" | Correct the [tag](https://aniwaffle.com/docs/emotion-tags) in the message. |
| "does not match any voice" | Choose another voice, or correct its name. |
| "Could not reach Aniwaffle" | Check the internet connection of Home Assistant. |

## Remove

Open the page of the integration, select **Delete** in the menu, then remove it in the Marketplace.

## Development

```shell
pip install "pytest-homeassistant[bluetooth]" mutagen ha-ffmpeg sentence-stream
pytest
```
