package net.runelite.client.plugins.botscape;

import java.awt.Color;
import java.awt.Dimension;
import java.awt.Graphics2D;
import java.awt.RadialGradientPaint;
import java.awt.image.BufferedImage;
import java.util.Map;
import java.util.Random;
import net.runelite.api.Client;
import net.runelite.api.Constants;
import net.runelite.api.GameState;
import net.runelite.api.Perspective;
import net.runelite.api.Player;
import net.runelite.api.Point;
import net.runelite.api.Scene;
import net.runelite.api.SceneTileModel;
import net.runelite.api.SceneTilePaint;
import net.runelite.api.Tile;
import net.runelite.api.WorldView;
import net.runelite.api.coords.LocalPoint;
import net.runelite.client.callback.ClientThread;
import net.runelite.client.ui.overlay.Overlay;
import net.runelite.client.ui.overlay.OverlayLayer;
import net.runelite.client.ui.overlay.OverlayPosition;

/**
 * The game's Christmas look (user-asked 2026-12-24): snow falling in the world and snow on the grass and dirt. Outdoors on
 * the main map only: not in dungeons, instances (raids, arenas) or under a roof; roads, floors and water stay as they are.
 * The server says whether it's on (GET /theme/{name}: the monitor's Holiday page, off / only the admins / everyone).
 * Purely how it's drawn: nothing in the game changes.
 */
class SnowOverlay extends Overlay
{
	private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(SnowOverlay.class);
	private static final int FLAKES = 420;
	/** The box of flakes around the camera's focus, in local units (128 a tile), and how high it reaches. */
	private static final int WIDE = 3600;
	private static final int HIGH = 1300;
	private static final int MAX_SIZE = 7;
	/** The main map's rows; the game keeps dungeons and most boss arenas north of it. */
	private static final int SURFACE_SOUTH = 2400;
	private static final int SURFACE_NORTH = 4160;
	/** A tile corner that isn't drawn. */
	private static final int HIDDEN_COLOR = 12345678;

	private final Client client;
	private final ClientThread clientThread;
	private final BufferedImage[] sprites = new BufferedImage[MAX_SIZE + 1];
	/** Each flake's own place in the box, fall speed, sway and size. */
	private final float[][] flakes = new float[FLAKES][6];
	private final long started = System.nanoTime();
	private volatile boolean running = true;
	private volatile boolean on;

	SnowOverlay(Client client, ClientThread clientThread)
	{
		this.client = client;
		this.clientThread = clientThread;
		setPosition(OverlayPosition.DYNAMIC);
		setLayer(OverlayLayer.ABOVE_SCENE);
		Random random = new Random(24);
		for (float[] f : flakes)
		{
			f[0] = random.nextFloat() * WIDE;
			f[1] = random.nextFloat() * WIDE;
			f[2] = random.nextFloat() * HIGH;
			f[3] = 130 + random.nextFloat() * 130;   // units a second
			f[4] = random.nextFloat() * 6.28f;
			f[5] = 0.7f + random.nextFloat() * 0.8f;
		}
		for (int size = 1; size <= MAX_SIZE; size++)
		{
			sprites[size] = sprite(size);
		}
		Thread t = new Thread(this::poll, "botscape-theme");
		t.setDaemon(true);
		t.start();
	}

	private static BufferedImage sprite(int size)
	{
		int px = size + 2;
		BufferedImage image = new BufferedImage(px, px, BufferedImage.TYPE_INT_ARGB);
		Graphics2D g = image.createGraphics();
		g.setPaint(new RadialGradientPaint(px / 2f, px / 2f, px / 2f, new float[]{0f, 0.45f, 1f},
			new Color[]{new Color(255, 255, 255, 235), new Color(255, 255, 255, 190), new Color(255, 255, 255, 0)}));
		g.fillRect(0, 0, px, px);
		g.dispose();
		return image;
	}

	void stop()
	{
		running = false;
		set(false);
	}

	/** Asks the server every 15 seconds, so the monitor's switch shows in open clients soon after. */
	private void poll()
	{
		while (running)
		{
			try
			{
				Player me = client.getGameState() == GameState.LOGGED_IN ? client.getLocalPlayer() : null;
				String name = me == null ? null : me.getName();
				if (name != null)
				{
					Map<String, Object> theme = Gateway.map(Gateway.get("/theme/" + Gateway.enc(name.toLowerCase())));
					if (theme.containsKey("snow") && running)
					{
						set(Boolean.TRUE.equals(theme.get("snow")));
					}
				}
			}
			catch (Exception e)
			{
				log.debug("Bot Scape: the theme couldn't be read", e);   // the server restarting: as it was
			}
			try
			{
				Thread.sleep(15_000);
			}
			catch (InterruptedException e)
			{
				return;
			}
		}
	}

	private void set(boolean snow)
	{
		if (on == snow)
		{
			return;
		}
		on = snow;
		clientThread.invokeLater(() ->
		{
			if (client.getGameState() == GameState.LOGGED_IN)
			{
				client.setGameState(GameState.LOADING);   // the ground is coloured when the map loads: load it again
			}
		});
	}

	private static boolean surface(int worldY)
	{
		return worldY >= SURFACE_SOUTH && worldY < SURFACE_NORTH;
	}

	// --- the ground -------------------------------------------------------------------------------------------------------

	/** The map is loaded but not yet drawn (or sent to the graphics card): the natural ground turns white here. */
	void onMapLoad(Scene scene)
	{
		if (!on || scene == null || scene.isInstance())
		{
			return;
		}
		try
		{
			paint(scene, scene.getExtendedTiles());
		}
		catch (RuntimeException e)
		{
			log.warn("Bot Scape: the snow on the ground failed", e);   // the map still loads, without it
		}
	}

	private static void paint(Scene scene, Tile[][][] tiles)
	{
		short[][] overlays = scene.getOverlayIds()[0];
		byte[][] settings = scene.getExtendedTileSettings()[0];
		int size = tiles[0].length;
		int edge = (size - Constants.SCENE_SIZE) / 2;
		int overlayShift = (overlays.length - size) / 2;
		int settingShift = (settings.length - size) / 2;
		for (int x = 0; x < size; x++)
		{
			for (int y = 0; y < tiles[0][x].length; y++)
			{
				Tile tile = tiles[0][x][y];
				if (tile == null || !surface(scene.getBaseY() + y - edge) || (at(settings, x + settingShift, y + settingShift) & Constants.TILE_FLAG_UNDER_ROOF) != 0)
				{
					continue;
				}
				boolean overlay = at(overlays, x + overlayShift, y + overlayShift) != 0;
				SceneTilePaint paint = tile.getSceneTilePaint();
				if (paint != null && !overlay && paint.getTexture() == -1)
				{
					paint.setSwColor(snow(paint.getSwColor()));
					paint.setSeColor(snow(paint.getSeColor()));
					paint.setNwColor(snow(paint.getNwColor()));
					paint.setNeColor(snow(paint.getNeColor()));
				}
				SceneTileModel model = tile.getSceneTileModel();
				if (model != null)
				{
					paint(model, overlay);
				}
			}
		}
	}

	/** A tile in pieces: where a road or a floor meets the grass, only its green pieces. */
	private static void paint(SceneTileModel model, boolean overlay)
	{
		int[] a = model.getTriangleColorA();
		int[] b = model.getTriangleColorB();
		int[] c = model.getTriangleColorC();
		int[] textures = model.getTriangleTextureId();
		for (int i = 0; i < a.length; i++)
		{
			if (textures != null && textures[i] != -1 || overlay && !(green(a[i]) && green(b[i]) && green(c[i])))
			{
				continue;
			}
			a[i] = snow(a[i]);
			b[i] = snow(b[i]);
			c[i] = snow(c[i]);
		}
	}

	private static int at(short[][] rows, int x, int y)
	{
		return x < 0 || y < 0 || x >= rows.length || y >= rows[x].length ? 0 : rows[x][y];
	}

	private static int at(byte[][] rows, int x, int y)
	{
		return x < 0 || y < 0 || x >= rows.length || y >= rows[x].length ? 0 : rows[x][y];
	}

	/** Grass by its colour (hue 0-63 in the game's packed colours: 10 is yellow, 21 green). */
	static boolean green(int color)
	{
		int hue = color >> 10 & 63;
		int saturation = color >> 7 & 7;
		return color != HIDDEN_COLOR && hue >= 9 && hue <= 26 && saturation >= 2;
	}

	/** A ground colour as snow: no colour, bright, with the hills' shading kept at half its strength. */
	static int snow(int color)
	{
		if (color == HIDDEN_COLOR || color < 0)
		{
			return color;
		}
		return Math.max(76, Math.min(116, 80 + (color & 127) / 2));
	}

	// --- the flakes -------------------------------------------------------------------------------------------------------

	@Override
	public Dimension render(Graphics2D g)
	{
		Player me = client.getLocalPlayer();
		WorldView world = client.getTopLevelWorldView();
		if (!on || me == null || world == null || client.getGameState() != GameState.LOGGED_IN || world.isInstance())
		{
			return null;
		}
		LocalPoint at = me.getLocalLocation();
		if (at == null || !surface(world.getBaseY() + at.getSceneY()))
		{
			return null;
		}
		byte[][][] settings = world.getTileSettings();
		int ground = Perspective.getTileHeight(client, at, world.getPlane());
		double seconds = (System.nanoTime() - started) / 1e9;
		// Fixed to the world, not to the player or the loaded map: walking goes through the flakes.
		long worldX = world.getBaseX() * 128L;
		long worldY = world.getBaseY() * 128L;
		java.awt.Shape clip = g.getClip();
		g.clipRect(client.getViewportXOffset(), client.getViewportYOffset(), client.getViewportWidth(), client.getViewportHeight());
		for (float[] f : flakes)
		{
			double sway = Math.sin(seconds * 0.9 + f[4]) * 45;
			int x = near(f[0] + seconds * 35 + sway - worldX, at.getX());
			int y = near(f[1] + Math.cos(seconds * 0.7 + f[4]) * 35 - worldY, at.getY());
			int up = (int) (HIGH - (f[2] + seconds * f[3]) % HIGH);
			int tileX = x >> 7;
			int tileY = y >> 7;
			if (tileX < 0 || tileY < 0 || tileX >= settings[0].length || tileY >= settings[0][tileX].length
				|| (settings[0][tileX][tileY] & Constants.TILE_FLAG_UNDER_ROOF) != 0)
			{
				continue;
			}
			int z = ground - up;   // heights count downwards
			Point p = Perspective.localToCanvas(client, x, y, z);
			if (p == null)
			{
				continue;
			}
			double dx = x - client.getCameraX();
			double dy = y - client.getCameraY();
			double dz = z - client.getCameraZ();
			double far = Math.max(150, Math.sqrt(dx * dx + dy * dy + dz * dz));
			int size = Math.max(1, Math.min(MAX_SIZE, (int) Math.round(client.getScale() * 9 * f[5] / far)));
			g.drawImage(sprites[size], p.getX() - size / 2 - 1, p.getY() - size / 2 - 1, null);
		}
		g.setClip(clip);
		return null;
	}

	/** [place] moved by whole boxes to within half a box of [center]. */
	static int near(double place, int center)
	{
		double d = (place - center) % WIDE;
		if (d < -WIDE / 2.0)
		{
			d += WIDE;
		}
		else if (d >= WIDE / 2.0)
		{
			d -= WIDE;
		}
		return (int) Math.round(center + d);
	}
}
