package net.runelite.client.plugins.botscape;

import java.awt.Color;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.Rectangle;
import java.awt.image.BufferedImage;
import java.util.List;
import java.util.Map;
import java.util.function.Supplier;
import net.runelite.api.Client;
import net.runelite.api.GameState;
import net.runelite.api.widgets.Widget;
import net.runelite.client.game.ItemManager;
import net.runelite.client.ui.overlay.Overlay;
import net.runelite.client.ui.overlay.OverlayLayer;
import net.runelite.client.ui.overlay.OverlayPosition;

/**
 * Watching an AI Arena fight, the client shows the watched bot, not the watcher (user-asked 2026-12-13: "log in as
 * the bot ... so I can see his inventory"): its 28 backpack slots drawn over the inventory tab, and a panel with its
 * name, hitpoints, prayer, special attack, protection prayer and worn gear. Only drawn: nothing is copied onto the
 * watcher's character (the live server's rule). The fight comes from the gateway's public fight card
 * (GET /arena/live/<match>, its side from GET /arena/watching/<name>), polled every 600 ms off the client thread.
 * The camera follows the bot your character rides: the other bot's name box has a Follow button that switches to it
 * (POST /arena/watch with the side), and the followed one says so (user-asked 2026-12-14: "a button ... so I can focus
 * my camera to either one, next to the name label").
 */
class ArenaViewOverlay extends Overlay
{
	private static final int INVENTORY_GROUP = 149;
	private static final Color SLOT = new Color(62, 53, 41);

	private final Client client;
	private final ItemManager items;
	private final Supplier<String> who;
	/** The watched bot (yours in your fight), and the one it fights. */
	private volatile Map<String, Object> side;
	private volatile Map<String, Object> other;
	/** Between fights: the last fight's result ("waiting" in /arena/watching), shown with "Waiting for the next fight". */
	private volatile Map<String, Object> waiting;
	private volatile boolean running = true;
	/** The watched match's whole fight card (its phase, ticks and both sides with their ladder records), from the poll. */
	private volatile Map<String, Object> card;
	/** The watched match and the side ridden ("a"/"b"), from the poll. */
	private volatile int match = -1;
	private volatile String riding = "a";
	/**
	 * Between fights (user-asked 2026-12-16): the bot followed (Watch on a bot in the hub or website: "Waiting for
	 * TicoTaco's next match...") and the matches running now, each a row to click to watch it at once. Where the rows
	 * were last drawn, with their match ids, for the clicks.
	 */
	private volatile String following = "";
	private volatile List<Object> liveMatches = List.of();
	private volatile java.util.List<Object[]> matchRows = java.util.List.of();
	private volatile long pickedUntil;
	/**
	 * While watching a fight (user-asked 2026-12-20: "you can also see that menu while others are fighting ... go back to
	 * that menu"): the "Other fights" button under the match card, and whether its list of the other matches is open.
	 */
	private volatile Rectangle otherButton;
	private volatile boolean otherOpen;
	/** Where the Follow button was last drawn (null: not shown), and a switch on its way (shown as "Switching..."). */
	private volatile Rectangle followButton;
	/** The followed bot's clicks to show (user-asked 2026-12-14): its tab opened, a click mark on what it clicked. */
	private final java.util.concurrent.ConcurrentLinkedQueue<Map<String, Object>> newClicks = new java.util.concurrent.ConcurrentLinkedQueue<>();
	private int lastClick = -1;
	private String lastClickBot = "";
	/** Click marks on screen: {component or -1, inventory slot or -1, when (ms)}. */
	private final java.util.List<long[]> marks = new java.util.concurrent.CopyOnWriteArrayList<>();
	/** The backpack grid's corner as last drawn (the slot marks). */
	private volatile java.awt.Point invOrigin;
	private final net.runelite.client.callback.ClientThread clientThread;
	private volatile long switchingUntil;

	/** Clicks on the Follow button (the plugin registers it with the MouseManager); every other click goes to the game. */
	final net.runelite.client.input.MouseListener mouse = new net.runelite.client.input.MouseAdapter()
	{
		@Override
		public java.awt.event.MouseEvent mousePressed(java.awt.event.MouseEvent e)
		{
			Rectangle b = followButton;
			if (b != null && b.contains(e.getPoint()))
			{
				e.consume();
				follow();
				return e;
			}
			Rectangle ob = otherButton;
			if (ob != null && ob.contains(e.getPoint()))
			{
				e.consume();
				otherOpen = !otherOpen;
				return e;
			}
			for (Object[] row : matchRows)
			{
				if (((Rectangle) row[0]).contains(e.getPoint()))
				{
					e.consume();
					otherOpen = false;
					watchMatch((Integer) row[1]);
					return e;
				}
			}
			return e;
		}

		@Override
		public java.awt.event.MouseEvent mouseReleased(java.awt.event.MouseEvent e)
		{
			return consumeOnButton(e);
		}

		@Override
		public java.awt.event.MouseEvent mouseClicked(java.awt.event.MouseEvent e)
		{
			return consumeOnButton(e);
		}

		private java.awt.event.MouseEvent consumeOnButton(java.awt.event.MouseEvent e)
		{
			Rectangle b = followButton;
			Rectangle ob = otherButton;
			if (b != null && b.contains(e.getPoint()) || ob != null && ob.contains(e.getPoint()))
			{
				e.consume();
			}
			for (Object[] row : matchRows)
			{
				if (((Rectangle) row[0]).contains(e.getPoint()))
				{
					e.consume();
				}
			}
			return e;
		}
	};

	ArenaViewOverlay(Client client, ItemManager items, Supplier<String> who, net.runelite.client.callback.ClientThread clientThread)
	{
		this.client = client;
		this.clientThread = clientThread;
		this.items = items;
		this.who = who;
		setPosition(OverlayPosition.DYNAMIC);
		setLayer(OverlayLayer.ABOVE_WIDGETS);
		Thread poller = new Thread(this::poll, "botscape-arena-view");
		poller.setDaemon(true);
		poller.start();
	}

	void stop()
	{
		running = false;
	}

	/** The followed bot's new clicks (each once; another bot followed starts over): to its tab and a mark. */
	/*
	 * The camera locked on the followed bot (user-asked 2026-12-15: "camera follow instant like in our main game"; it
	 * trailed when the bot ran: the camera follows your own hidden character, drawn as an invisible npc, which glides
	 * at its own speed behind the bot). While spectating, the camera's focus is put on the bot itself every frame, at
	 * its drawn (smoothed) position, in the oculus orb's mode (the client then leaves the focus alone); mouse turning
	 * and zoom work as always. The focus point's axes are found from where it is when the lock starts: one of
	 * Y and Z is the height, the other matches your character's tile.
	 */
	private boolean cameraLocked;
	private boolean heightIsY;
	private double heightOffset;

	/** The client thread, every frame (BotScapePlugin.onBeforeRender). */
	void lockCamera()
	{
		String name = followedName();
		net.runelite.api.Player bot = name == null ? null : findPlayer(name);
		net.runelite.api.coords.LocalPoint lp = bot == null ? null : bot.getLocalLocation();
		if (lp == null)
		{
			unlockCamera();
			return;
		}
		net.runelite.api.WorldView wv = client.getTopLevelWorldView();
		if (!cameraLocked)
		{
			net.runelite.api.Player me = client.getLocalPlayer();
			net.runelite.api.coords.LocalPoint mine = me == null ? null : me.getLocalLocation();
			if (mine == null)
			{
				return;
			}
			double y = client.getCameraFocalPointY(), z = client.getCameraFocalPointZ();
			heightIsY = Math.abs(z - mine.getY()) < Math.abs(y - mine.getY());
			int ground = net.runelite.api.Perspective.getTileHeight(client, mine, wv.getPlane());
			heightOffset = (heightIsY ? y : z) - ground;
			client.setOculusOrbState(1);
			cameraLocked = true;
		}
		double height = net.runelite.api.Perspective.getTileHeight(client, lp, wv.getPlane()) + heightOffset;
		client.setCameraFocalPointX(lp.getX());
		if (heightIsY)
		{
			client.setCameraFocalPointZ(lp.getY());
			client.setCameraFocalPointY(height);
		}
		else
		{
			client.setCameraFocalPointY(lp.getY());
			client.setCameraFocalPointZ(height);
		}
	}

	/** The camera back to following your own character (the watch ended, or the plugin stops). */
	void unlockCamera()
	{
		if (cameraLocked)
		{
			client.setOculusOrbState(0);
			cameraLocked = false;
		}
	}

	private net.runelite.api.Player findPlayer(String name)
	{
		for (net.runelite.api.Player p : client.getTopLevelWorldView().players())
		{
			if (p != null && p.getName() != null && p.getName().replace(' ', ' ').equalsIgnoreCase(name))
			{
				return p;
			}
		}
		return null;
	}

	/** The followed bot's name as shown in the game while spectating, else null (the chat line shows it). */
	String followedName()
	{
		Map<String, Object> s = side;
		if (s == null)
		{
			return null;
		}
		// The card's name first (the arena character itself can be "Arena_3a1" when its bot has no shown name).
		String name = Gateway.str(s.get("shownName")).trim();
		if (name.isEmpty())
		{
			name = Gateway.str(s.get("name")).trim();
		}
		return name.isEmpty() ? null : name;
	}

	private void takeClicks(Map<String, Object> side)
	{
		String bot = Gateway.str(side.get("bot"));
		if (!bot.equals(lastClickBot))
		{
			lastClickBot = bot;
			newClicks.clear();   // another bot followed: the last one's clicks no longer play
			lastClick = Integer.MAX_VALUE;   // the clicks already there are old: only newer ones
		}
		int newest = -1;
		for (Object o : Gateway.list(side.get("clicks")))
		{
			Map<String, Object> c = Gateway.map(o);
			int id = Gateway.num(c.get("id"));
			newest = Math.max(newest, id);
			if (id > lastClick)
			{
				newClicks.add(c);
			}
		}
		if (newest >= 0)
		{
			lastClick = lastClick == Integer.MAX_VALUE ? newest : Math.max(lastClick, newest);
		}
	}

	/** The side panel's tabs (the game's toplevel_sidebutton_switch, script 915). */
	private static int tabIndex(String tab)
	{
		switch (tab)
		{
			case "combat": return 0;
			case "inventory": return 3;
			case "prayer": return 5;
			case "magic": return 6;
			default: return -1;
		}
	}

	/** Ride the other bot: the server moves the camera's character to it (off the client thread). */
	private void follow()
	{
		int m = match;
		String name = who.get();
		if (m < 0 || name == null || System.currentTimeMillis() < switchingUntil)
		{
			return;
		}
		String side = "b".equals(riding) ? "a" : "b";
		switchingUntil = System.currentTimeMillis() + 3000;
		Thread t = new Thread(() ->
		{
			try
			{
				Gateway.post("/arena/watch", Map.of("match", m, "side", side, "name", name.toLowerCase()));
			}
			catch (Exception ignored)
			{
				// Offline: the button comes back and can be pressed again.
			}
		}, "botscape-arena-follow");
		t.setDaemon(true);
		t.start();
	}

	/** A match picked from the waiting list: watched now (the bot followed, if any, still takes over when it fights). */
	private void watchMatch(int id)
	{
		String name = who.get();
		if (name == null || System.currentTimeMillis() < pickedUntil)
		{
			return;
		}
		pickedUntil = System.currentTimeMillis() + 3000;
		Thread t = new Thread(() ->
		{
			try
			{
				Gateway.post("/arena/watch", Map.of("match", id, "name", name.toLowerCase()));
			}
			catch (Exception ignored)
			{
				// Offline or the match just ended: the list comes back and can be clicked again.
			}
		}, "botscape-arena-pick");
		t.setDaemon(true);
		t.start();
	}

	private void poll()
	{
		while (running)
		{
			Map<String, Object> next = null;
			Map<String, Object> nextOther = null;
			Map<String, Object> nextWaiting = null;
			int nextMatch = -1;
			String nextRiding = riding;
			Map<String, Object> nextCard = null;
			try
			{
				String name = who.get();
				if (name != null && client.getGameState() == GameState.LOGGED_IN)
				{
					Map<String, Object> w = Gateway.map(Gateway.get("/arena/watching/" + Gateway.enc(name.toLowerCase())));
					Object match = w.get("match");
					following = Gateway.str(w.get("following"));
					if (Boolean.TRUE.equals(w.get("waiting")))
					{
						nextWaiting = Gateway.map(w.get("last"));
					}
					liveMatches = Gateway.list(w.get("matches"));
					if (Boolean.TRUE.equals(w.get("watching")) && match != null)
					{
						Map<String, Object> card = Gateway.map(Gateway.get("/arena/live/" + Gateway.num(match)));
						nextCard = card;
						boolean b = "b".equals(w.get("side"));
						nextMatch = Gateway.num(match);
						nextRiding = b ? "b" : "a";
						Map<String, Object> s = Gateway.map(card.get(b ? "b" : "a"));
						Map<String, Object> o = Gateway.map(card.get(b ? "a" : "b"));
						next = s.isEmpty() ? null : s;
						nextOther = o.isEmpty() ? null : o;
						takeClicks(s);
					}
				}
			}
			catch (Exception e)
			{
				next = side;   // a missed poll keeps the last view
				nextOther = other;
				nextWaiting = waiting;
				nextMatch = this.match;
				nextCard = this.card;
			}
			this.card = nextCard;
			if (!nextRiding.equals(riding))
			{
				switchingUntil = 0;   // the switch arrived
			}
			this.match = nextMatch;
			riding = nextRiding;
			waiting = nextWaiting;
			side = next;
			other = nextOther;
			try
			{
				Thread.sleep(600);
			}
			catch (InterruptedException e)
			{
				return;
			}
		}
	}

	@Override
	public Dimension render(Graphics2D g)
	{
		Map<String, Object> wait = waiting;
		followButton = null;
		otherButton = null;
		if (wait == null)
		{
			matchRows = java.util.List.of();
		}
		if (wait != null)
		{
			drawResult(g, wait);
			return null;
		}
		Map<String, Object> c = card;
		if (c != null)
		{
			drawIntro(g, c);
		}
		Map<String, Object> s = side;
		if (s == null || s.get("hp") == null)
		{
			newClicks.clear();
			scheduled.clear();
			return null;
		}
		// The followed bot's clicks, one after another (user-reported 2026-12-14: "it clicks like multiple clicks same
		// time": a tick's eat, switches and prayers came together): each tick's are spread over its 600 ms, as a player
		// makes them. Each: the drawn cursor glides there, its tab opens, the click's mark.
		long now = System.currentTimeMillis();
		java.util.List<Map<String, Object>> batch = new java.util.ArrayList<>();
		for (Map<String, Object> click; (click = newClicks.poll()) != null; )
		{
			batch.add(click);
		}
		if (!batch.isEmpty())
		{
			long step = Math.max(70, Math.min(MOVE_MS + 60, 560 / batch.size()));
			long at = Math.max(now, nextFree);
			for (Map<String, Object> click : batch)
			{
				scheduled.add(new Object[]{click, at, step});
				at += step;
			}
			nextFree = at;
		}
		for (Object[] due; (due = scheduled.peek()) != null && (long) due[1] <= now; )
		{
			scheduled.poll();
			@SuppressWarnings("unchecked") Map<String, Object> click = (Map<String, Object>) due[0];
			long move = Math.min(MOVE_MS, (long) ((long) due[2] * 0.6));
			int tab = tabIndex(Gateway.str(click.get("tab")));
			if (tab >= 0)
			{
				clientThread.invokeLater(() -> client.runScript(915, tab));
			}
			Object comp = click.get("component");
			// Kind: 0 an interface element, 1 the opponent, 2 the floor (a walk: its tile in [4], [5]).
			boolean floor = "floor".equals(click.get("tab"));
			long[] mark = {comp instanceof Number ? ((Number) comp).longValue() : -1, click.get("slot") instanceof Number ? ((Number) click.get("slot")).longValue() : -1,
				now + move, floor ? 2 : "world".equals(click.get("tab")) ? 1 : 0,
				floor && click.get("x") instanceof Number ? ((Number) click.get("x")).longValue() : 0,
				floor && click.get("z") instanceof Number ? ((Number) click.get("z")).longValue() : 0};
			// The drawn cursor glides there (the bots have no mouse: it shows where each click goes); its target is found
			// each frame, as a click's tab opens a frame later.
			cursorFrom = cursorAt(now);
			cursorMark = mark;
			cursorStart = now;
			cursorMove = move;
			marks.add(mark);
		}
		// Its prayers on and its levels come in the watcher's own prayer tab now (the server sends them, display only).
		// Only what the game doesn't show (user-asked 2026-12-13: "I can see their hps in game", the panels looked
		// bad): your bot's backpack over your inventory tab with its name, prayer and spec beside it (the orbs show
		// the watcher's own); the other bot's name, prayer and spec with its backpack at the top left. RuneLite's own
		// overlay look and the game's fonts.
		// The names, prayer, spec and Follow are on the match card at the top now (user-asked 2026-12-15: "this label
		// can stay on the whole match ... no need the inv names then").
		drawInventory(g, Gateway.list(s.get("inventory")));
		drawMarks(g);
		Map<String, Object> o = other;
		if (o != null && o.get("hp") != null)
		{
			int w = 4 * CELL_W + 2 * PAD;
			int h = 7 * CELL_H + 2 * PAD;
			background(g, new Rectangle(8, 30, w, h));
			drawGrid(g, Gateway.list(o.get("inventory")), 8 + PAD, 30 + PAD);
		}
		return null;
	}

	private static final int CELL_W = 42, CELL_H = 36, PAD = 6, HEADER_H = 32;
	private static final long MARK_MS = 400;

	/** Where a mark goes on screen: its element's middle, the backpack slot's, or the opponent (a world click). */
	private java.awt.Point markPoint(long[] m)
	{
		if (m.length > 5 && m[3] == 2)
		{
			// The floor tile it walks to, on the ground (where a player's yellow cross shows).
			net.runelite.api.WorldView wv = client.getTopLevelWorldView();
			net.runelite.api.coords.LocalPoint lp = net.runelite.api.coords.LocalPoint.fromWorld(wv, (int) m[4], (int) m[5]);
			if (lp == null)
			{
				return null;
			}
			net.runelite.api.Point c = net.runelite.api.Perspective.localToCanvas(client, lp, wv.getPlane(), 0);
			// Off the view (or the corner: the scene not drawn yet): no mark and no cursor jump.
			if (c == null || c.getX() <= 2 && c.getY() <= 2 || c.getX() < 0 || c.getY() < 0
				|| c.getX() > client.getCanvasWidth() || c.getY() > client.getCanvasHeight())
			{
				return null;
			}
			return new java.awt.Point(c.getX(), c.getY());
		}
		if (m.length > 3 && m[3] == 1)
		{
			Map<String, Object> o = other;
			String name = o == null ? "" : Gateway.str(o.get("name"));
			for (net.runelite.api.Player p : client.getTopLevelWorldView().players())
			{
				if (p != null && p.getName() != null && p.getName().replace('\u00a0', ' ').equalsIgnoreCase(name))
				{
					net.runelite.api.Point c = net.runelite.api.Perspective.localToCanvas(client, p.getLocalLocation(), client.getTopLevelWorldView().getPlane(),
						p.getLogicalHeight() / 2);
					return c == null ? null : new java.awt.Point(c.getX(), c.getY());
				}
			}
			return null;
		}
		Rectangle r = null;
		if (m[0] >= 0)
		{
			Widget w = client.getWidget((int) (m[0] >>> 16), (int) (m[0] & 0xFFFF));
			if (w != null && !w.isHidden())
			{
				r = w.getBounds();
			}
		}
		else if (m[1] >= 0 && invOrigin != null)
		{
			int slot = (int) m[1];
			r = new Rectangle(invOrigin.x + (slot % 4) * CELL_W, invOrigin.y + (slot / 4) * CELL_H, 36, 32);
		}
		return r == null ? null : new java.awt.Point(r.x + r.width / 2, r.y + r.height / 2);
	}

	/** The game's own click cross (its 4 red frames, 100 ms each) on what the followed bot clicked, once the cursor is there. */
	private void drawMarks(Graphics2D g)
	{
		long now = System.currentTimeMillis();
		SpritePixelsCache sprites = crossSprites();
		for (long[] m : marks)
		{
			long age = now - m[2];
			if (age > MARK_MS)
			{
				marks.remove(m);
				continue;
			}
			if (age < 0)
			{
				continue;   // the cursor is on its way
			}
			java.awt.Point c = markPoint(m);
			if (c == null)
			{
				continue;
			}
			int frame = (int) Math.min(3, age / 100);
			// A walk's cross is the game's yellow one, every other click's red.
			BufferedImage img = sprites == null ? null : m[3] == 2 ? sprites.yellow(frame) : sprites.red(frame);
			if (img != null)
			{
				g.drawImage(img, c.x - img.getWidth() / 2, c.y - img.getHeight() / 2, null);
			}
			else
			{
				int size = (int) (9 * (1 - age / (double) MARK_MS)) + 3;
				g.setStroke(new java.awt.BasicStroke(2f));
				g.setColor(m[3] == 2 ? new Color(255, 230, 0, 220) : new Color(255, 0, 0, 220));
				g.drawLine(c.x - size, c.y - size, c.x + size, c.y + size);
				g.drawLine(c.x - size, c.y + size, c.x + size, c.y - size);
				g.setStroke(new java.awt.BasicStroke(1f));
			}
		}
		drawCursor(g, now);
	}

	/** The game's cross sprites (BotMouseOverlay's): frames 0-3 the yellow ones, 4-7 the red. Read once, on the client thread. */
	private static final class SpritePixelsCache
	{
		private final BufferedImage[] images;

		SpritePixelsCache(BufferedImage[] images)
		{
			this.images = images;
		}

		BufferedImage red(int frame)
		{
			int i = 4 + frame;
			return i < images.length ? images[i] : null;
		}

		/** Frames 0-3: the yellow cross (a click on the floor). */
		BufferedImage yellow(int frame)
		{
			return frame < images.length ? images[frame] : null;
		}
	}

	private SpritePixelsCache cross;

	private SpritePixelsCache crossSprites()
	{
		if (cross == null)
		{
			net.runelite.api.SpritePixels[] px = client.getCrossSprites();
			if (px == null || px.length < 8)
			{
				return null;
			}
			BufferedImage[] images = new BufferedImage[px.length];
			for (int i = 0; i < px.length; i++)
			{
				images[i] = px[i] == null ? null : px[i].toBufferedImage();
			}
			cross = new SpritePixelsCache(images);
		}
		return cross;
	}

	// The drawn cursor (user-asked 2026-12-14: "see his mouse movement"): it glides to each click's target in MOVE_MS
	// (eased) and rests there until the next one.
	private static final long MOVE_MS = 220;
	private volatile java.awt.Point cursorFrom, cursorTo;
	private volatile long[] cursorMark;
	private volatile long cursorStart;
	private volatile long cursorMove = MOVE_MS;
	/** Clicks waiting their turn: {click, when, its share of the tick}; the next free moment. */
	private final java.util.ArrayDeque<Object[]> scheduled = new java.util.ArrayDeque<>();
	private long nextFree;

	private java.awt.Point cursorAt(long now)
	{
		long[] m = cursorMark;
		java.awt.Point found = m == null ? null : markPoint(m);
		if (found != null)
		{
			cursorTo = found;
		}
		java.awt.Point to = cursorTo;
		if (to == null)
		{
			return null;
		}
		java.awt.Point from = cursorFrom == null ? to : cursorFrom;
		double t = Math.min(1, (now - cursorStart) / (double) Math.max(1, cursorMove));
		double e = 1 - Math.pow(1 - t, 3);
		return new java.awt.Point((int) Math.round(from.x + (to.x - from.x) * e), (int) Math.round(from.y + (to.y - from.y) * e));
	}

	/** Where the drawn cursor was lately ({x, y, when}): its fading trail. */
	private final java.util.ArrayDeque<long[]> trail = new java.util.ArrayDeque<>();
	private static final long TRAIL_MS = 260;

	/**
	 * The bot's cursor (user-asked 2026-12-15: "something nicer, a dot with a small fading trail"): a warm white dot
	 * with a soft glow, and behind it the way it just came, thinning and fading out in TRAIL_MS.
	 */
	private void drawCursor(Graphics2D g, long now)
	{
		java.awt.Point c = cursorAt(now);
		if (c == null)
		{
			trail.clear();
			return;
		}
		long[] last = trail.peekLast();
		if (last == null || last[0] != c.x || last[1] != c.y)
		{
			trail.addLast(new long[]{c.x, c.y, now});
		}
		while (!trail.isEmpty() && now - trail.peekFirst()[2] > TRAIL_MS)
		{
			trail.pollFirst();
		}
		Object aa = g.getRenderingHint(java.awt.RenderingHints.KEY_ANTIALIASING);
		g.setRenderingHint(java.awt.RenderingHints.KEY_ANTIALIASING, java.awt.RenderingHints.VALUE_ANTIALIAS_ON);
		java.awt.Stroke stroke = g.getStroke();
		long[] prev = null;
		for (long[] t : trail)
		{
			if (prev != null)
			{
				double fresh = 1 - (now - t[2]) / (double) TRAIL_MS;   // 1 new .. 0 gone
				g.setStroke(new java.awt.BasicStroke((float) (1 + 4 * fresh), java.awt.BasicStroke.CAP_BUTT, java.awt.BasicStroke.JOIN_ROUND));
				g.setColor(new Color(255, 236, 190, (int) (170 * fresh)));
				g.drawLine((int) prev[0], (int) prev[1], (int) t[0], (int) t[1]);
			}
			prev = t;
		}
		g.setStroke(stroke);
		// The glow, then the dot with a thin dark edge (seen on light ground too).
		g.setPaint(new java.awt.RadialGradientPaint(new java.awt.geom.Point2D.Float(c.x, c.y), 13f, new float[]{0f, 1f},
			new Color[]{new Color(255, 235, 180, 190), new Color(255, 235, 180, 0)}));
		g.fill(new java.awt.geom.Ellipse2D.Float(c.x - 13, c.y - 13, 26, 26));
		g.setColor(new Color(255, 250, 235));
		g.fill(new java.awt.geom.Ellipse2D.Float(c.x - 5, c.y - 5, 10, 10));
		g.setColor(new Color(60, 40, 10, 110));
		g.draw(new java.awt.geom.Ellipse2D.Float(c.x - 5, c.y - 5, 10, 10));
		g.setRenderingHint(java.awt.RenderingHints.KEY_ANTIALIASING, aa);
	}
	/** The followed bot's tag, and the Follow button's outline. */
	private static final String FOLLOWING = "Following";
	private static final Color FOLLOW_ON = new Color(0, 200, 83);
	/** The side panel's row of tab icons above the inventory. */
	private static final int TABS_H = 36;

	/**
	 * The match card at the top middle (user-asked 2026-12-14: "who vs who and their mmr records"; 2026-12-15: for the
	 * whole match, and the panels' name labels gone): each side's bot (its AI version), owner, tier and rank, MMR,
	 * wins and losses, its streak or placement games (a ranked match; a practice match has none), then live: prayer
	 * and special energy, the prayer it's on and a freeze; and Follow on the side not followed (Following on the other).
	 */
	private void drawIntro(Graphics2D g, Map<String, Object> c)
	{
		boolean rated = Boolean.TRUE.equals(c.get("rated"));
		Map<String, Object> a = Gateway.map(c.get("a")), b = Gateway.map(c.get("b"));
		Map<String, Object> ra = Gateway.map(a.get("record")), rb = Gateway.map(b.get("record"));
		if (Gateway.str(a.get("shownName")).isEmpty() && Gateway.str(a.get("name")).isEmpty())
		{
			return;
		}
		java.awt.Font bold = net.runelite.client.ui.FontManager.getRunescapeBoldFont();
		java.awt.Font plain = net.runelite.client.ui.FontManager.getRunescapeFont();
		java.awt.Font small = net.runelite.client.ui.FontManager.getRunescapeSmallFont();
		String[][] la = introLines(a, rated ? ra : java.util.Collections.emptyMap()), lb = introLines(b, rated ? rb : java.util.Collections.emptyMap());
		String[][] sa = liveLines(a), sb = liveLines(b);
		int colW = 90;
		for (String[][] side : new String[][][]{la, lb})
		{
			for (int i = 0; i < side.length; i++)
			{
				colW = Math.max(colW, g.getFontMetrics(i == 0 ? bold : i == 1 ? small : plain).stringWidth(side[i][0]));
			}
		}
		for (String[][] side : new String[][][]{sa, sb})
		{
			for (String[] line : side)
			{
				colW = Math.max(colW, g.getFontMetrics(small).stringWidth(line[0]));
			}
		}
		int vsW = g.getFontMetrics(bold).stringWidth("VS") + 28;
		int rows = Math.max(la.length, lb.length), live = Math.max(sa.length, sb.length);
		int w = 2 * colW + vsW + 2 * PAD + 8;
		int h = 22 + rows * 16 + 6 + live * 13 + 2 * PAD;
		int x = (client.getViewportWidth() - w) / 2 + client.getViewportXOffset(), y = client.getViewportYOffset() + 30;
		background(g, new Rectangle(x, y, w, h));
		g.setFont(bold);
		String title = rated ? "Ranked match" : "Practice match";
		text(g, title, x + (w - g.getFontMetrics().stringWidth(title)) / 2, y + PAD + 12, new Color(255, 152, 31));
		int top = y + PAD + 32;
		g.setFont(bold);
		text(g, "VS", x + PAD + colW + (vsW - g.getFontMetrics().stringWidth("VS")) / 2, top + 16, new Color(255, 152, 31));
		boolean switching = System.currentTimeMillis() < switchingUntil;
		for (int side = 0; side < 2; side++)
		{
			String[][] lines = side == 0 ? la : lb;
			String[][] status = side == 0 ? sa : sb;
			int cx = side == 0 ? x + PAD : x + PAD + colW + vsW;
			for (int i = 0; i < lines.length; i++)
			{
				g.setFont(i == 0 ? bold : i == 1 ? small : plain);
				int tw = g.getFontMetrics().stringWidth(lines[i][0]);
				// Left column right-aligned towards the VS, right column left-aligned: the two face each other.
				text(g, lines[i][0], side == 0 ? cx + colW - tw : cx, top + i * 16, introColor(lines[i][1]));
			}
			int ly = top + rows * 16 + 4;
			g.setFont(small);
			for (int i = 0; i < status.length; i++)
			{
				int tw = g.getFontMetrics().stringWidth(status[i][0]);
				text(g, status[i][0], side == 0 ? cx + colW - tw : cx, ly + i * 13, introColor(status[i][1]));
			}
			// No Follow button (user-asked 2026-12-15: "no need the follow button"): the other side's column is the
			// switch, lit up under the mouse.
			boolean followed = (side == 0 ? "a" : "b").equals(riding);
			if (!followed && !switching)
			{
				Rectangle col = new Rectangle(cx - 4, top - 14, colW + 8, rows * 16 + 6 + live * 13 + 10);
				java.awt.Point mp = client.getMouseCanvasPosition() == null ? null
					: new java.awt.Point(client.getMouseCanvasPosition().getX(), client.getMouseCanvasPosition().getY());
				if (mp != null && col.contains(mp))
				{
					g.setColor(new Color(255, 255, 255, 18));
					g.fillRoundRect(col.x, col.y, col.width, col.height, 6, 6);
				}
				followButton = col;
			}
		}
		drawOtherFights(g, x + w / 2, y + h + 4);
	}

	/**
	 * "Other fights (N)" under the match card (user-asked 2026-12-20: "you can also see that menu while others are
	 * fighting"): a click opens the list of the other running matches, a row click watches that one (as between fights).
	 */
	private void drawOtherFights(Graphics2D g, int midX, int y)
	{
		List<Object> live = liveMatches;
		java.awt.Font plain = net.runelite.client.ui.FontManager.getRunescapeFont();
		java.awt.Font small = net.runelite.client.ui.FontManager.getRunescapeSmallFont();
		java.awt.Point mp = client.getMouseCanvasPosition() == null ? null
			: new java.awt.Point(client.getMouseCanvasPosition().getX(), client.getMouseCanvasPosition().getY());
		boolean open = otherOpen;
		String label = System.currentTimeMillis() < pickedUntil ? "Taking you there..."
			: "Other fights (" + live.size() + ") " + (open ? "(hide)" : "(show)");
		g.setFont(small);
		int bw = g.getFontMetrics().stringWidth(label) + 16;
		Rectangle b = new Rectangle(midX - bw / 2, y, bw, 16);
		boolean over = mp != null && b.contains(mp);
		background(g, b);
		if (over || open)
		{
			g.setColor(new Color(255, 152, 31, over ? 70 : 40));
			g.fill(b);
		}
		text(g, label, b.x + 8, b.y + 12, new Color(255, 152, 31));
		otherButton = b;
		if (!open)
		{
			return;
		}
		java.util.List<String> rows = new java.util.ArrayList<>();
		for (Object o : live)
		{
			Map<String, Object> m = Gateway.map(o);
			rows.add("#" + Gateway.num(m.get("id")) + "   " + Gateway.str(m.get("a")) + "  vs  " + Gateway.str(m.get("b"))
				+ (Boolean.TRUE.equals(m.get("rated")) ? "" : "  (test)"));
		}
		g.setFont(plain);
		int w = g.getFontMetrics().stringWidth("No other fights right now.") + 16;
		for (String r : rows)
		{
			w = Math.max(w, g.getFontMetrics().stringWidth(r) + 16);
		}
		w += 2 * PAD;
		int h = Math.max(1, rows.size()) * 20 + 2 * PAD - 2;
		int x = midX - w / 2, ty = y + 20;
		background(g, new Rectangle(x, ty, w, h));
		if (rows.isEmpty())
		{
			text(g, "No other fights right now.", x + PAD + 8, ty + PAD + 13, new Color(180, 180, 180));
			return;
		}
		java.util.List<Object[]> drawn = new java.util.ArrayList<>();
		int ry = ty + PAD;
		for (int i = 0; i < rows.size(); i++)
		{
			Rectangle r = new Rectangle(x + PAD, ry, w - 2 * PAD, 18);
			boolean on = mp != null && r.contains(mp);
			g.setColor(on ? new Color(255, 152, 31, 70) : new Color(255, 255, 255, 18));
			g.fill(r);
			text(g, rows.get(i), r.x + 8, r.y + 13, on ? Color.WHITE : new Color(220, 220, 220));
			drawn.add(new Object[]{r, Gateway.num(Gateway.map(live.get(i)).get("id"))});
			ry += 20;
		}
		matchRows = drawn;
	}

	/** A side's live lines under its record: prayer and special energy; the prayer it's on and a freeze. */
	private static String[][] liveLines(Map<String, Object> side)
	{
		if (side.get("hp") == null)
		{
			return new String[0][];
		}
		java.util.List<String[]> out = new java.util.ArrayList<>();
		out.add(new String[]{"Prayer " + Gateway.num(side.get("prayer")) + "/" + Gateway.num(side.get("maxPrayer")) + "  Spec " + Gateway.num(side.get("spec")) + "%", "w"});
		String protect = Gateway.str(side.get("protect"));
		String more = (protect.isEmpty() ? "" : "Pray " + protect) + (Gateway.num(side.get("frozen")) > 0 ? (protect.isEmpty() ? "" : "  ") + "Frozen" : "");
		out.add(new String[]{more.isEmpty() ? " " : more, "m"});
		return out.toArray(new String[0][]);
	}

	/** One side's lines, {text, colour: n name, m muted, t tier, w white}: name (and AI version), owner, tier, MMR, record. */
	private static String[][] introLines(Map<String, Object> side, Map<String, Object> r)
	{
		java.util.List<String[]> out = new java.util.ArrayList<>();
		String name = Gateway.str(side.get("shownName"));
		Map<String, Object> brain = Gateway.map(r.get("brain"));
		long steps = brain.get("steps") instanceof Number ? ((Number) brain.get("steps")).longValue() : -1;
		out.add(new String[]{name + (steps >= 0 ? " v" + steps / 1_000_000 : ""), "n"});
		out.add(new String[]{Gateway.str(side.get("owner")) + "'s bot", "m"});
		if (r.isEmpty())
		{
			return out.toArray(new String[0][]);
		}
		String tier = Gateway.str(r.get("tier"));
		int rank = Gateway.num(r.get("rank"));
		out.add(new String[]{tier.isEmpty() ? "Unranked" : tier + (rank > 0 ? "  #" + rank : ""), "t:" + tier});
		out.add(new String[]{Gateway.num(r.get("mmr")) + " MMR", "w"});
		int draws = Gateway.num(r.get("draws"));
		out.add(new String[]{Gateway.num(r.get("wins")) + "W - " + Gateway.num(r.get("losses")) + "L" + (draws > 0 ? " - " + draws + "D" : ""), "w"});
		if (!Boolean.TRUE.equals(r.get("placed")))
		{
			out.add(new String[]{"Placement " + Gateway.num(r.get("placements")) + "/5", "m"});
		}
		else
		{
			int streak = Gateway.num(r.get("streak"));
			if (streak >= 2)
			{
				out.add(new String[]{streak + " wins in a row", "m"});
			}
			else if (streak <= -2)
			{
				out.add(new String[]{-streak + " losses in a row", "m"});
			}
		}
		return out.toArray(new String[0][]);
	}

	/** The ladder's tier colours (the hub's .t-<tier>; Iron and Mithril a little lighter on the dark panel), else the line's kind. */
	private static Color introColor(String kind)
	{
		if (kind.startsWith("t:"))
		{
			switch (kind.substring(2))
			{
				case "Bronze": return new Color(0xc07a3f);
				case "Iron": return new Color(0x9a9da3);
				case "Steel": return new Color(0xb9c2cc);
				case "Mithril": return new Color(0x8487e6);
				case "Adamant": return new Color(0x4caf6a);
				case "Rune": return new Color(0x3fc7d6);
				case "Dragon": return new Color(0xe0544a);
				default: return new Color(180, 180, 180);
			}
		}
		switch (kind)
		{
			case "n": return Color.WHITE;
			case "m": return new Color(180, 180, 180);
			default: return Color.WHITE;
		}
	}

	/**
	 * Between fights, at the top middle: the last fight's result (user-asked 2026-12-13: "who won and by what dmg vs
	 * other"), then "Waiting for the next fight..." (user-asked: "Waiting for other fights").
	 */
	private void drawResult(Graphics2D g, Map<String, Object> last)
	{
		java.util.List<String[]> lines = new java.util.ArrayList<>();   // {text, colour: t title, w white, m muted}
		String a = Gateway.str(last.get("a")), b = Gateway.str(last.get("b")), winner = Gateway.str(last.get("winner"));
		if (!a.isEmpty() && !b.isEmpty())
		{
			lines.add(new String[]{winner.isEmpty() ? "No winner: " + a + " vs " + b : winner + " won!", "t"});
			List<Object> dealt = Gateway.list(last.get("dealt")), hp = Gateway.list(last.get("hp"));
			if (dealt.size() == 2)
			{
				lines.add(new String[]{"Damage  " + a + " " + Gateway.num(dealt.get(0)) + "  -  " + Gateway.num(dealt.get(1)) + " " + b, "w"});
			}
			if (hp.size() == 2)
			{
				lines.add(new String[]{"Hitpoints left  " + Gateway.num(hp.get(0)) + "  -  " + Gateway.num(hp.get(1))
					+ "   (" + Gateway.num(last.get("ticks")) + " ticks)", "w"});
			}
		}
		String f = following;
		lines.add(new String[]{f == null || f.isEmpty() ? "Waiting for the next fight..." : "Waiting for " + f + "'s next match...", "m"});
		List<Object> live = liveMatches;
		if (!live.isEmpty())
		{
			lines.add(new String[]{System.currentTimeMillis() < pickedUntil ? "Taking you there..." : "Or watch a match now (click one):", "w"});
		}
		java.awt.Font bold = net.runelite.client.ui.FontManager.getRunescapeBoldFont();
		java.awt.Font plain = net.runelite.client.ui.FontManager.getRunescapeFont();
		int w = 0;
		for (String[] l : lines)
		{
			w = Math.max(w, g.getFontMetrics("t".equals(l[1]) ? bold : plain).stringWidth(l[0]));
		}
		java.util.List<String> rows = new java.util.ArrayList<>();
		for (Object o : live)
		{
			Map<String, Object> m = Gateway.map(o);
			rows.add("#" + Gateway.num(m.get("id")) + "   " + Gateway.str(m.get("a")) + "  vs  " + Gateway.str(m.get("b"))
				+ (Boolean.TRUE.equals(m.get("rated")) ? "" : "  (test)"));
		}
		for (String r : rows)
		{
			w = Math.max(w, g.getFontMetrics(plain).stringWidth(r) + 16);
		}
		w += 2 * PAD + 10;
		int h = lines.size() * 17 + rows.size() * 20 + 2 * PAD + (rows.isEmpty() ? 0 : 4);
		int x = (client.getViewportWidth() - w) / 2 + client.getViewportXOffset(), y = client.getViewportYOffset() + 40;
		background(g, new Rectangle(x, y, w, h));
		int ty = y + PAD + 13;
		for (String[] l : lines)
		{
			g.setFont("t".equals(l[1]) ? bold : plain);
			int tw = g.getFontMetrics().stringWidth(l[0]);
			text(g, l[0], x + (w - tw) / 2, ty, "t".equals(l[1]) ? new Color(255, 152, 31) : "m".equals(l[1]) ? new Color(180, 180, 180) : Color.WHITE);
			ty += 17;
		}
		// The running matches: a row each, lit under the mouse; a click watches it (the mouse listener above).
		java.util.List<Object[]> drawn = new java.util.ArrayList<>();
		java.awt.Point mouse = client.getMouseCanvasPosition() == null ? null
			: new java.awt.Point(client.getMouseCanvasPosition().getX(), client.getMouseCanvasPosition().getY());
		int ry = ty - 10;
		g.setFont(plain);
		for (int i = 0; i < rows.size(); i++)
		{
			Rectangle r = new Rectangle(x + PAD, ry, w - 2 * PAD, 18);
			boolean over = mouse != null && r.contains(mouse);
			g.setColor(over ? new Color(255, 152, 31, 70) : new Color(255, 255, 255, 18));
			g.fill(r);
			text(g, rows.get(i), r.x + 8, r.y + 13, over ? Color.WHITE : new Color(220, 220, 220));
			drawn.add(new Object[]{r, Gateway.num(Gateway.map(live.get(i)).get("id"))});
			ry += 20;
		}
		matchRows = drawn;
	}

	private static void background(Graphics2D g, Rectangle r)
	{
		net.runelite.client.ui.overlay.components.BackgroundComponent bg = new net.runelite.client.ui.overlay.components.BackgroundComponent();
		bg.setBackgroundColor(net.runelite.client.ui.overlay.components.ComponentConstants.STANDARD_BACKGROUND_COLOR);
		bg.setRectangle(r);
		bg.render(g);
	}

	/** A box with the bot's name and its prayer, spec and protection prayer, [w] wide at (x, y). */
	private void drawHeader(Graphics2D g, Map<String, Object> s, int x, int y, int w)
	{
		background(g, new Rectangle(x, y, w, HEADER_H + 2 * PAD - 4));
		header(g, s, x + PAD, y + PAD);
	}

	/** The bot's name as it shows, and an AI bot's version (its training in millions of steps, as the hub's "v2202"). */
	private static String title(Map<String, Object> s)
	{
		String name = Gateway.str(s.get("name"));
		Object steps = s.get("steps");
		return (name.isEmpty() ? Gateway.str(s.get("bot")) : name) + (steps instanceof Number ? " v" + ((Number) steps).longValue() / 1_000_000 : "");
	}

	/** "Prayer 53/70  Spec 50%  Pray magic  Frozen". */
	private static String status(Map<String, Object> s)
	{
		String protect = Gateway.str(s.get("protect"));
		return "Prayer " + Gateway.num(s.get("prayer")) + "/" + Gateway.num(s.get("maxPrayer"))
			+ "  Spec " + Gateway.num(s.get("spec")) + "%"
			+ (protect.isEmpty() ? "" : "  Pray " + protect)
			+ (Gateway.num(s.get("frozen")) > 0 ? "  Frozen" : "");
	}

	/** The widest of the header's two lines, in their fonts (+1 for the shadow). */
	private static int headerWidth(Graphics2D g, Map<String, Object> s)
	{
		int a = g.getFontMetrics(net.runelite.client.ui.FontManager.getRunescapeBoldFont()).stringWidth(title(s))
			+ 6 + g.getFontMetrics(net.runelite.client.ui.FontManager.getRunescapeSmallFont()).stringWidth(FOLLOWING);
		int b = g.getFontMetrics(net.runelite.client.ui.FontManager.getRunescapeSmallFont()).stringWidth(status(s));
		return Math.max(a, b) + 1;
	}

	/** The name (game's bold font, orange like OSRS titles), then the status line. */
	private static void header(Graphics2D g, Map<String, Object> s, int x, int y)
	{
		g.setFont(net.runelite.client.ui.FontManager.getRunescapeBoldFont());
		text(g, title(s), x, y + 12, new Color(255, 152, 31));
		g.setFont(net.runelite.client.ui.FontManager.getRunescapeSmallFont());
		text(g, status(s), x, y + 26, Color.WHITE);
	}

	/** Text with the game's black shadow. */
	private static void text(Graphics2D g, String t, int x, int y, Color c)
	{
		g.setColor(Color.BLACK);
		g.drawString(t, x + 1, y + 1);
		g.setColor(c);
		g.drawString(t, x, y);
	}

	/** The bot's backpack over the inventory tab's 28 slots (the watcher's own items covered); its bounds, or null. */
	private Rectangle drawInventory(Graphics2D g, List<Object> inv)
	{
		Widget inventory = client.getWidget(INVENTORY_GROUP, 0);
		if (inventory == null || inventory.isHidden())
		{
			return null;
		}
		Rectangle all = inventory.getBounds();
		g.setColor(SLOT);
		g.fill(all);
		// The grid's corner: the first slot's, when the game placed it inside the tab, else the tab's (centred).
		Widget first = inventory.getChild(0);
		Rectangle f = first == null ? null : first.getBounds();
		java.awt.Point origin = f != null && f.width > 0 && all.contains(f.x + 1, f.y + 1)
			? new java.awt.Point(f.x, f.y)
			: new java.awt.Point(all.x + (all.width - (3 * CELL_W + 36)) / 2, all.y + (all.height - (6 * CELL_H + 32)) / 2);
		invOrigin = origin;
		for (Object o : inv)
		{
			Map<String, Object> item = Gateway.map(o);
			int i = Gateway.num(item.get("slot"));
			if (i < 0 || i >= 28)
			{
				continue;
			}
			// Every slot from one 4 x 7 grid (42 x 36 a slot) from the first slot's corner: the slots' own widgets are
			// only placed for items the watcher has (one at the screen's top left, "random floating potion"), and mixing
			// the two left the rows uneven (user-reported 2026-12-13).
			item(g, item, new Rectangle(origin.x + (i % 4) * CELL_W, origin.y + (i / 4) * CELL_H, 36, 32));
		}
		return all;
	}

	/** A backpack as a 4 x 7 grid at (x, y), like the inventory tab: the other bot's. */
	private void drawGrid(Graphics2D g, List<Object> inv, int x, int y)
	{
		for (Object o : inv)
		{
			Map<String, Object> item = Gateway.map(o);
			int slot = Gateway.num(item.get("slot"));
			if (slot >= 0 && slot < 28)
			{
				item(g, item, new Rectangle(x + (slot % 4) * CELL_W, y + (slot / 4) * CELL_H, CELL_W, CELL_H));
			}
		}
	}

	private void item(Graphics2D g, Map<String, Object> item, Rectangle b)
	{
		int count = Gateway.num(item.get("count"));
		BufferedImage img = items.getImage(Gateway.num(item.get("id")), count, count > 1);
		if (img != null)
		{
			g.drawImage(img, b.x + (b.width - img.getWidth()) / 2, b.y + (b.height - img.getHeight()) / 2, null);
		}
	}
}
